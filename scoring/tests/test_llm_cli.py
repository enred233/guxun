import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

from stocknews_scoring import InstrumentLite, RawNews
from stocknews_scoring import llm_cli
from stocknews_scoring.heuristic import EntityMatcher
from stocknews_scoring.prompts import build_prompt


def test_builds_chinese_prompt_with_item_metadata_and_bounded_summary():
    news = RawNews(
        "example-1", "Company raises guidance", "披" * 400 + "摘要不应包含这句话",
        "Reuters", datetime(2026, 11, 24, 2, 30, tzinfo=timezone.utc), "media", "en",
        instrument_hints=["NVDA.US"],
    )
    candidate = InstrumentLite("NVDA.US", "NVDA", "US", "英伟达", "NVIDIA")

    prompt = build_prompt(
        [news], [candidate], ["同一公司的上次预告"],
        associations={news.id: EntityMatcher([candidate]).associate(news)},
    )
    payload = json.loads(prompt.rsplit("\n", 1)[-1])

    assert payload == {
        "news": [{
            "id": "example-1", "title": "Company raises guidance", "summary": "披" * 400,
            "source_name": "Reuters", "source_type": "media", "published_at": "2026-11-24T02:30:00+00:00",
            "lang": "en", "instrument_candidates": {"mentioned": [], "themes": {}, "hints": ["NVDA.US"]},
        }],
        "candidates": [{
            "instrument_id": "NVDA.US", "name_zh": "英伟达", "name_en": "NVIDIA", "market": "US",
        }],
        "recent_titles": ["同一公司的上次预告"],
    }
    for clause in ("<<<JSON", "JSON>>>", "港股通", "新奇度", "目标价", "不要使用工具", "匿名消息", "待证实"):
        assert clause in prompt


def test_parses_kimi_transcript_with_thoughts_ansi_and_resume_footer():
    # Representative Kimi text-mode transcript. Terminal control sequences and
    # the resume footer are emitted by the CLI, outside the model answer.
    output = (
        "\x1b[2m• 用户需要严格 JSON，先按新闻顺序整理。\x1b[0m\r\n"
        "• 传闻的真实性需要标注，输出格式为 <<<JSON ... JSON>>>。\r\n"
        "<<<JSON\r\n"
        '[{"id":"rumor-1","title_zh":"据称某公司 CEO 或将回归",'
        '"is_rumor":true,"credibility":35}, null, {"id":"official-2"}]\r\n'
        "JSON>>>\r\n"
        "\r\nTo resume this session, run:\r\n  kimi --session example-session\r\n"
    )
    result = llm_cli.parse_response(output)
    assert result[0]["is_rumor"] is True
    assert result[0]["title_zh"] == "据称某公司 CEO 或将回归"
    assert result[1:] == [None, {"id": "official-2"}]


def test_parses_real_kimi_stdout_with_a_bullet_prefixed_answer():
    fixture = Path(__file__).parent / "fixtures" / "kimi-2.4.1-smoke.txt"
    output = fixture.read_text(encoding="utf-8")
    assert output.startswith("• <<<JSON")
    assert [item["id"] for item in llm_cli.parse_response(output)] == [
        "sample-earnings-cn", "sample-guidance-en", "sample-rumor-cn", "sample-recycled-en", "sample-macro-cn",
    ]


def test_parses_bulleted_single_line_and_literal_delimiter_in_json():
    output = '• <<<JSON[{"id":"JSON>>>"}]JSON>>>\nTo resume this session, run ...'
    assert llm_cli.parse_response(output) == [{"id": "JSON>>>"}]


@pytest.mark.parametrize("output", [
    '\ufeff[{"id":"ok"}]',
    'answer:\n```json\n[{"id":"ok"}]\n```\n',
    '<<<JSON\n```json\n[{"id":"ok"}]\n```\nJSON>>>',
    'Model output:\n  [{"id":"ok"}]\nDone.',
    '```json\n[{"id":"example"}]\n```\n<<<JSON[{"id":"ok"}]JSON>>>',
])
def test_accepts_markers_fences_or_plain_arrays(output):
    assert llm_cli.parse_response(output) == [{"id": "ok"}]


@pytest.mark.parametrize("output", ['<<<JSON[{"id":"broken"},]JSON>>>', '{"id":"single"}', 'No response'])
def test_requires_a_parseable_array(output):
    with pytest.raises(ValueError, match="JSON array"):
        llm_cli.parse_response(output)


@pytest.mark.parametrize("long_prompt", [False, True])
def test_kimi_routes_short_and_long_prompts(monkeypatch, tmp_path, long_prompt):
    executable = str(tmp_path / "kimi.exe")
    monkeypatch.setattr(llm_cli.shutil, "which", lambda _: executable)
    prompt = "中文🙂" * (8_000 if long_prompt else 5)
    directories = []

    def invoke(command, args, directory, timeout):
        directories.append(directory)
        assert command == executable
        assert args[:4] == ["-m", "kimi-code/k3.1-pro", "--auto", "-p"]
        assert timeout == 240
        if long_prompt:
            assert "读取当前目录下 task.md" in args[-1]
            assert (directory / "task.md").read_text(encoding="utf-8") == prompt
            assert [path.name for path in directory.iterdir()] == ["task.md"]
        else:
            assert args[-1] == prompt
            assert list(directory.iterdir()) == []
        return "<<<JSON[]JSON>>>"

    monkeypatch.setattr(llm_cli, "_invoke", invoke)
    assert llm_cli.run_llm("kimi", prompt, 240) == "<<<JSON[]JSON>>>"
    assert not directories[0].exists()


def test_codex_passes_stdin_and_reads_last_message_file(monkeypatch, tmp_path):
    executable = str(tmp_path / "codex.cmd")
    monkeypatch.setattr(llm_cli.shutil, "which", lambda _: executable)
    prompt = '中文由 stdin 传入，保留引号以及 & | %PATH% 符号'

    def invoke(command, args, directory, timeout, prompt_input):
        assert command == executable
        assert args == [
            "exec", "-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=medium",
            "-s", "read-only", "--skip-git-repo-check", "--ephemeral", "-o", "out.txt", "-",
        ]
        assert list(directory.iterdir()) == []
        assert timeout == 15
        assert prompt_input == prompt
        (directory / args[-2]).write_text('<<<JSON[{"id":"file"}]JSON>>>', encoding="utf-8")
        return '<<<JSON[{"id":"stdout"}]JSON>>>'

    monkeypatch.setattr(llm_cli, "_invoke", invoke)
    assert llm_cli.parse_response(llm_cli.run_llm("codex", prompt, 15)) == [{"id": "file"}]


def test_kimi_retries_without_auto_only_for_prompt_mode_conflict(monkeypatch, tmp_path):
    executable = str(tmp_path / "kimi.exe")
    monkeypatch.setattr(llm_cli.shutil, "which", lambda _: executable)
    times = iter([100.0, 102.0])
    monkeypatch.setattr(llm_cli, "monotonic", lambda: next(times))
    prompt = "中文🙂" * 8_000
    calls = []

    def invoke(command, args, directory, timeout):
        calls.append((command, args, directory, timeout))
        assert (directory / "task.md").read_text(encoding="utf-8") == prompt
        if "--auto" in args:
            raise subprocess.CalledProcessError(1, command, stderr="Cannot combine --prompt with --auto.\n")
        return "<<<JSON[]JSON>>>"

    monkeypatch.setattr(llm_cli, "_invoke", invoke)
    assert llm_cli.run_llm("kimi", prompt, 5) == "<<<JSON[]JSON>>>"
    first, second = calls
    assert first[1] == ["-m", "kimi-code/k3.1-pro", "--auto", "-p", llm_cli._READ_TASK]
    assert second == (executable, ["-m", "kimi-code/k3.1-pro", "-p", llm_cli._READ_TASK], first[2], 3.0)


def test_kimi_does_not_retry_other_cli_errors(monkeypatch, tmp_path):
    executable = str(tmp_path / "kimi.exe")
    monkeypatch.setattr(llm_cli.shutil, "which", lambda _: executable)
    invoke = Mock(side_effect=subprocess.CalledProcessError(1, executable, stderr="Authentication required"))
    monkeypatch.setattr(llm_cli, "_invoke", invoke)
    with pytest.raises(subprocess.CalledProcessError):
        llm_cli.run_llm("kimi", "新闻", 5)
    invoke.assert_called_once()


def test_kimi_low_reasoning_override_is_local_to_translation_child(monkeypatch, tmp_path):
    executable = str(tmp_path / "kimi.exe")
    monkeypatch.setattr(llm_cli.shutil, "which", lambda _: executable)
    monkeypatch.setenv("KIMI_MODEL_THINKING_EFFORT", "max")
    invoke = Mock(return_value="[]")
    monkeypatch.setattr(llm_cli, "_invoke", invoke)

    assert llm_cli.run_llm("kimi", "翻译新闻", 45, reasoning_effort="low") == "[]"
    assert invoke.call_args.args[1] == ["-m", llm_cli.KIMI_MODEL, "-p", "翻译新闻"]
    assert invoke.call_args.kwargs == {"env_overrides": {"KIMI_MODEL_THINKING_EFFORT": "low"}}
    assert os.environ["KIMI_MODEL_THINKING_EFFORT"] == "max"


def test_invoke_passes_utf8_stdin_and_timeout_to_subprocess(monkeypatch, tmp_path):
    class FakeProcess:
        returncode = 0
        communicate = Mock(return_value=("答案", ""))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    process = FakeProcess()
    spawn = Mock(return_value=process)
    monkeypatch.setattr(llm_cli.subprocess, "Popen", spawn)
    executable = str(tmp_path / "codex.exe")

    assert llm_cli._invoke(executable, ["exec", "-"], tmp_path, 3.0, "新闻") == "答案"
    spawn.assert_called_once()
    args, kwargs = spawn.call_args
    environment = kwargs.pop("env")
    assert (args, kwargs) == (([executable, "exec", "-"],), dict(
        cwd=tmp_path, encoding="utf-8", errors="replace",
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=os.name != "nt",
    ))
    assert (environment["PYTHONUTF8"], environment["PYTHONIOENCODING"]) == ("1", "utf-8")
    assert environment.get("PATH") == os.environ.get("PATH")
    process.communicate.assert_called_once_with(input="新闻", timeout=3.0)

    process.communicate.side_effect = subprocess.TimeoutExpired("codex", 3.0)
    kill_tree = Mock()
    monkeypatch.setattr(llm_cli, "_kill_tree", kill_tree)
    with pytest.raises(subprocess.TimeoutExpired):
        llm_cli._invoke(executable, ["exec", "-"], tmp_path, 3.0, "新闻")
    kill_tree.assert_called_once_with(process)


@pytest.mark.skipif(os.name != "nt" or shutil.which("cmd.exe") is None, reason="Windows CMD shim")
def test_windows_shim_forwards_input_without_shell_expansion(tmp_path):
    # A batch wrapper consumes only fixed flags. Characters from the news stay
    # on stdin, including %, !, |, &, and quotes.
    path = tmp_path / "cli test & %PATH%.cmd"
    path.write_text("@echo off\nset /p line=\nset line\n", encoding="ascii")
    assert llm_cli._invoke(str(path), [], tmp_path, 5, '"x" & | %PATH% !\n') == (
        'line="x" & | %PATH% !\n'
    )


def test_invoke_decodes_utf8_from_a_python_cli_on_a_gbk_locale(monkeypatch, tmp_path):
    # Python children write to a pipe in the ANSI code page (cp936 on Chinese Windows) unless told otherwise.
    for name in ("PYTHONUTF8", "PYTHONIOENCODING"):
        monkeypatch.delenv(name, raising=False)
    script = tmp_path / "child.py"
    script.write_text("print('<<<JSON[\"业绩预增\"]JSON>>>')", encoding="utf-8")
    assert llm_cli.parse_response(llm_cli._invoke(sys.executable, [str(script)], tmp_path, 30)) == ["业绩预增"]


@pytest.mark.skipif(os.name != "nt", reason="Windows refuses to delete a directory holding an open file")
def test_cleanup_failure_does_not_discard_a_successful_answer(monkeypatch, tmp_path):
    executable = str(tmp_path / "codex.exe")
    monkeypatch.setattr(llm_cli.shutil, "which", lambda _: executable)
    handles = []

    def invoke(command, args, directory, timeout, prompt_input):
        handles.append(open(directory / "busy.tmp", "w"))  # e.g. antivirus or a lingering helper process
        return "<<<JSON[]JSON>>>"

    monkeypatch.setattr(llm_cli, "_invoke", invoke)
    try:
        assert llm_cli.run_llm("codex", "新闻", 5) == "<<<JSON[]JSON>>>"
    finally:
        handles[0].close()
        shutil.rmtree(Path(handles[0].name).parent, ignore_errors=True)


@pytest.mark.parametrize("message", [
    "额度已用完",
    "配额不足",
    "HTTP 429: 5-hour quota reached",
    "You exceeded your current quota",
    "too many requests",
])
def test_quota_error_detects_real_outage_messages(message):
    assert llm_cli.quota_error(message)


@pytest.mark.parametrize("message", [
    "回购额度已获通过",
    "公司拟使用回购额度回购股份",
    "提高出口配额以保障供给",
    "credit spread widened after the announcement",
])
def test_quota_error_ignores_financial_wording(message):
    assert not llm_cli.quota_error(message)
