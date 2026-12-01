# Known Issues

These are current limitations of a self-hosted install. None of them block the public OSS release, but they are useful to know when you interpret scores or quotes.

## Some OpenAI batches fall back to heuristic scoring

If a model response is truncated (for example by `max_output_tokens`) or cannot be parsed as JSON, that batch is scored with the deterministic rules and later batches still go to the configured LLM. A truncated body is not treated as a quota error and does not start the long cooldown. Persistent rate limits honor `Retry-After` with a short backoff; an insufficient-quota or billing error still triggers the longer scorer cooldown.

If the share of heuristic results is higher than you expect, raise `OPENAI_MAX_OUTPUT_TOKENS` or rescore the affected window (see [SCORING.md](SCORING.md)).

## Quote timestamps can race with scoring

Quote caches may be written from more than one provider in a single ingest/score cycle. If a first snapshot expires while a news item is waiting on the scoring lock, the news row can keep an earlier reaction score even though a later `/v1/quotes` response already shows a fresher price. The displayed price remains the latest usable quote; the missed path is a narrow false-negative on a `score_up` style refresh, not a wrong last price.

## A late trade can be skipped after a mid-cycle scoring interrupt

Once a quote cache has accepted a trade's volume and time, an identical reprint of that receipt is treated as a duplicate. If scoring is interrupted after the cache updates but before the news reaction is written, the same receipt will not be applied again. A genuinely newer trade is required before the reaction is recomputed.

## Unconfirmed quote ticks can replace the displayed last price

A same-source price revision with no incremental volume, or a zero-volume snapshot after a provider switch, can change the last price and `as_of` that the client shows before cumulative volume has confirmed the tick. Reaction scores are not supposed to move on that unconfirmed tick, but the quote you see might.

## Official sources are required to settle a rumor

A rumor stays unverified when the only follow-up is a media confirmation, a media denial, or a report that an exchange has asked for comment. An official announcement from the same issuer (including a clarification on an exchange or company IR site) can still mark the item confirmed or denied. Inquiry-letter excerpts that merely say something was "formally confirmed" do not settle the case. This is intentional.

## Unofficial feeds and quoted delays

Free news and quote endpoints can rate-limit, drop connections, or change shape without notice. The backend isolates those failures per source and falls back where it can, but a provider may stay `cooling` or `down` in `/v1/server-info` until it recovers. `delay_seconds` values are estimates for those unofficial endpoints, not exchange-certified latencies. Disable any source you do not want the server to call.
