"""Run the locally authenticated scoring CLIs and extract their JSON arrays."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from .prompts import PROMPT_VERSION

KIMI_MODEL = "kimi-code/k3.1-pro"
CODEX_MODEL = "gpt-6.2-sol"
# openai version is computed at call time so OPENAI_MODEL can change.
MODEL_VERSIONS = {
    "openai": f"openai-gpt-5.4-mini/{PROMPT_VERSION}",
    "kimi": f"kimi-k3.1-pro/{PROMPT_VERSION}",
    "codex": f"codex-{CODEX_MODEL}/{PROMPT_VERSION}",
}


def is_llm_verdict_version(version: str) -> bool:
    """True if this score may carry a structured LLM claim verdict.

    Accepts dated OpenAI snapshots such as openai-gpt-5.4-mini-2026-03-17/prompt-v4.
    """
    if version in MODEL_VERSIONS.values():
        return True
    prefix, sep, suffix = version.partition("/")
    return bool(sep) and suffix == PROMPT_VERSION and prefix.startswith("openai-") and prefix != "openai-"


def version_for(provider: str) -> str:
    if provider == "openai":
        from .openai_api import version_label
        return version_label()
    return MODEL_VERSIONS[provider]

# Leave room below Windows' 32,767 UTF-16 code-unit CreateProcess limit.
_DIRECT_PROMPT_LIMIT = 30_000
_READ_TASK = (
    "读取当前目录下 task.md 并按其要求只输出结果。只允许使用读取工具读取这一个文件，"
    "不要访问其它文件、写文件、执行命令或搜索。"
)
# Python-based CLIs encode a piped stdout in the ANSI code page (cp936/GBK on Chinese Windows) by default.
_CHILD_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
_ANSI_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
_MARKED = re.compile(r"<<<JSON\s*", re.IGNORECASE)
_FENCED = re.compile(r"```(?:json)?\s*", re.IGNORECASE)
_ARRAY_START = re.compile(r"^[ \t]*(?=\[)", re.MULTILINE)
_QUOTA_ERROR = re.compile(
    r"(?<![\w.])429(?![\w.%])|too many requests|(?:rate|usage)[ _-]?limit|"
    r"(?:quota|credit|usage).{0,30}(?:exceeded|exhausted|reached|limit)|"
    r"(?:exceeded|exhausted|reached|insufficient).{0,30}(?:quota|credit)|"
    r"额度.{0,12}(?:用完|不足|超|尽|已满)|(?:用完|不足|超限|已尽|已满).{0,12}额度|"
    r"配额.{0,12}(?:用完|不足|超|尽|已满)|(?:用完|不足|超限|已尽|已满).{0,12}配额|"
    r"用量上限|请求过于频繁",
    re.IGNORECASE,
)


class QuotaError(RuntimeError):
    """The provider has temporarily refused further calls."""



def looks_like_json_answer(output: str) -> bool:
    """True if the text looks like a scoring JSON payload, even if truncated."""
    if not isinstance(output, str) or not output.strip():
        return False
    cleaned = _ANSI_ESCAPE.sub("", output)
    if _MARKED.search(cleaned) or _FENCED.search(cleaned):
        return True
    return _ARRAY_START.search(cleaned) is not None


def quota_error(*messages: str | None) -> bool:
    return any(_QUOTA_ERROR.search(_ANSI_ESCAPE.sub("", message)) for message in messages if isinstance(message, str))


def _command(executable: str, args: list[str]) -> tuple[str | list[str], dict[str, str] | None]:
    if os.name != "nt":
        return [executable, *args], None

    path = Path(executable)
    if path.suffix.lower() == ".ps1":
        shim = path.with_suffix(".cmd")
        if shim.is_file():
            path = shim
        else:
            powershell = shutil.which("pwsh") or shutil.which("powershell")
            if powershell is None:
                raise FileNotFoundError("PowerShell is required by the CLI shim")
            return [powershell, "-NoProfile", "-NonInteractive", "-File", str(path), *args], None

    if path.suffix.lower() not in {".cmd", ".bat"}:
        return [str(path), *args], None

    # Only fixed CLI arguments reach cmd.exe. Codex receives arbitrary text via stdin,
    # and Kimi shims receive a fixed instruction to read task.md.
    environment = dict(os.environ, STOCKNEWS_SCORING_CLI=str(path))
    comspec = os.environ.get("ComSpec") or shutil.which("cmd.exe") or "cmd.exe"
    shell = subprocess.list2cmdline([comspec])
    arguments = subprocess.list2cmdline(args)
    return f'{shell} /d /v:off /s /c ""%STOCKNEWS_SCORING_CLI%" {arguments}"', environment


def _kill_tree(process: subprocess.Popen[str]) -> None:
    if os.name == "nt":
        taskkill = shutil.which("taskkill.exe")
        if taskkill is not None:
            try:
                subprocess.run(
                    [taskkill, "/pid", str(process.pid), "/t", "/f"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()


def _invoke(
    executable: str,
    args: list[str],
    directory: Path,
    timeout: float,
    prompt_input: str | None = None,
    *, env_overrides: dict[str, str] | None = None,
) -> str:
    cmd, env = _command(executable, args)
    env = {**(os.environ if env is None else env), **_CHILD_ENV, **(env_overrides or {})}
    with subprocess.Popen(
        cmd,
        cwd=directory,
        env=env,
        stdin=subprocess.PIPE if prompt_input is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        start_new_session=os.name != "nt",
    ) as process:
        try:
            stdout, stderr = process.communicate(input=prompt_input, timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            _kill_tree(process)
            raise
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, cmd, stdout, stderr)
    if quota_error(stderr):
        try:
            parse_response(stdout)
        except ValueError:
            # Preserve a side-channel report for CLIs that exit successfully on API errors.
            if not (directory / "out.txt").is_file():
                raise QuotaError("provider quota was reached") from None
    return stdout


def run_llm(llm: str, prompt: str, timeout: float, *, reasoning_effort: str | None = None) -> str:
    """Run one model invocation. The caller serializes calls across scoring instances."""
    if llm == "openai":
        from . import openai_api, openai_usage
        try:
            return openai_api.run_openai(prompt, timeout)
        except (openai_usage.BudgetExceeded, openai_usage.ProviderQuota) as exc:
            raise QuotaError(str(exc)) from exc
    if llm not in MODEL_VERSIONS:
        raise ValueError(f"Unsupported scoring CLI: {llm}")
    executable = shutil.which(llm)
    if executable is None:
        raise FileNotFoundError(f"Scoring CLI not found on PATH: {llm}")
    executable = os.path.abspath(executable)

    # A file still held open (antivirus, a lingering helper) must not discard an answer already received.
    with TemporaryDirectory(prefix=f"stocknews-{llm}-", ignore_cleanup_errors=True) as temporary:
        directory = Path(temporary)
        if llm == "kimi":
            args = ["-m", KIMI_MODEL]
            options = {}
            if reasoning_effort is None:
                args.append("--auto")
            else:
                options["env_overrides"] = {"KIMI_MODEL_THINKING_EFFORT": reasoning_effort}
            args.append("-p")
            # Batch shims go through cmd.exe even with shell=False. Keep arbitrary news
            # away from the shell regardless of prompt length when using those shims.
            shim = os.name == "nt" and Path(executable).suffix.lower() in {".cmd", ".bat", ".ps1"}
            command_line = subprocess.list2cmdline([executable, *args, prompt])
            if shim or len(command_line.encode("utf-16-le")) // 2 >= _DIRECT_PROMPT_LIMIT:
                (directory / "task.md").write_text(prompt, encoding="utf-8")
                prompt = _READ_TASK
            deadline = monotonic() + timeout
            try:
                return _invoke(executable, [*args, prompt], directory, timeout, **options)
            except subprocess.CalledProcessError as exc:
                # Kimi Code 2.4.1 rejects --auto with its non-interactive prompt mode.
                remaining = deadline - monotonic()
                if ("--auto" not in args or remaining <= 0
                        or "cannot combine --prompt with --auto" not in (exc.stderr or "").casefold()):
                    raise
                args.remove("--auto")
                return _invoke(executable, [*args, prompt], directory, remaining, **options)

        output = directory / "out.txt"
        args = [
            "exec", "-m", CODEX_MODEL, "-c", f"model_reasoning_effort={reasoning_effort or 'medium'}",
            "-s", "read-only", "--skip-git-repo-check", "--ephemeral", "-o", output.name, "-",
        ]
        stdout = _invoke(executable, args, directory, timeout, prompt_input=prompt)
        if output.is_file():
            response = output.read_text(encoding="utf-8-sig")
            if response.strip():
                return response
        return stdout


def _as_array(text: str) -> list[object] | None:
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, list) else None


def parse_response(output: str) -> list[object]:
    """Return the response array intact for per-news schema validation."""
    cleaned = _ANSI_ESCAPE.sub("", output).lstrip("\ufeff")
    lines = []
    for line in cleaned.split("\n"):
        head = line.lstrip()
        if head.startswith("• "):
            # Newer Kimi versions also prefix the first answer line with a bullet.
            line = head[2:].lstrip()
            if not line.upper().startswith(("<<<JSON", "```")):
                continue
        if head.startswith("To resume this session"):
            break
        lines.append(line)
    cleaned = "\n".join(lines)

    decoder = json.JSONDecoder()
    for pattern, terminator in ((_MARKED, "JSON>>>"), (_FENCED, "```")):
        for start in reversed(list(pattern.finditer(cleaned))):
            try:
                value, end = decoder.raw_decode(cleaned, start.end())
            except (ValueError, RecursionError):
                continue
            if isinstance(value, list) and cleaned[end:].lstrip().upper().startswith(terminator):
                return value

    result = _as_array(cleaned)
    if result is not None:
        return result

    # Some CLI versions add extra text around an unmarked JSON answer.
    for start in _ARRAY_START.finditer(cleaned):
        try:
            value, _ = decoder.raw_decode(cleaned, start.end())
        except (ValueError, RecursionError):
            continue
        if isinstance(value, list):
            return value
    raise ValueError("Scoring CLI did not return a JSON array")
