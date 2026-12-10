"""Approximate USD cost from saved usage; not an invoice or account-balance check."""
import json

from app.config import ROOT


def main():
    tts_cost = 0.0
    tts_seconds = 0.0
    for path in (ROOT / "test_data").glob("*/turn-*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        usage = data["usage"]
        input_details = usage.get("input_token_details", {})
        output_details = usage.get("output_token_details", {})
        cached = input_details.get("cached_tokens_details", {})
        text_in = input_details.get("text_tokens", usage.get("input_tokens", 0))
        audio_in = input_details.get("audio_tokens", 0)
        # Standard GPT-Realtime-2.1-mini per 1M tokens: text .60/2.40; audio 10/20.
        tts_cost += ((text_in - cached.get("text_tokens", 0)) * .6
                     + cached.get("text_tokens", 0) * .06
                     + (audio_in - cached.get("audio_tokens", 0)) * 10
                     + cached.get("audio_tokens", 0) * .3
                     + output_details.get("text_tokens", 0) * 2.4
                     + output_details.get("audio_tokens", 0) * 20) / 1_000_000
        tts_seconds += data["seconds"]
    live = json.loads((ROOT / "reports" / "live-results.json").read_text(encoding="utf-8"))
    transcription = 0.0
    summaries = 0.0
    for job in live["results"].values():
        result = job["result"]
        transcription += result["duration_seconds"] / 60 * .0045
        usage = result["usage"]["summary"]
        details = usage.get("input_tokens_details", {})
        cached = details.get("cached_tokens", 0)
        write_details = details.get("cache_write_tokens_details", {})
        write_12h = write_details.get("ttl_12h_tokens", 0)
        write_30m = write_details.get("ttl_30m_tokens", 0)
        regular = max(0, usage["input_tokens"] - cached - write_12h - write_30m)
        # GPT-6.2-sol Standard: input 2, output 10, cached .1, writes 2.5/5 USD per 1M.
        summaries += (regular * 2 + cached * .1 + write_30m * 2.5 + write_12h * 5
                      + usage["output_tokens"] * 10) / 1_000_000
    report = {"currency": "USD", "tts": round(tts_cost, 6),
              "tts_generated_seconds_before_tempo_adjustment": round(tts_seconds, 2),
              "transcription": round(transcription, 6), "summaries": round(summaries, 6),
              "total": round(tts_cost + transcription + summaries, 6),
              "rate_date": "2026-12-10",
              "sources": ["https://developers.openai.com/api/docs/pricing",
                          "https://developers.openai.com/api/docs/models/gpt-transcribe"],
              "note": "Estimate from successful saved usage, including cache writes; no taxes or billing reconciliation."}
    (ROOT / "reports" / "cost-estimate.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
