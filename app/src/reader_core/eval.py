"""Compare the keyword baseline with LLM ranking on the labeled corpus."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

from .models import Item
from .ranking import Scored, keyword_baseline, rank_with_openrouter


def load(corpus: Path):
    intents = json.loads((corpus / "intentions.json").read_text())
    rows = [json.loads(l) for l in (corpus / "items.jsonl").read_text().splitlines() if l.strip()]
    items = [
        Item(
            provider=r["provider"], external_id=r["id"], canonical_url=f"https://eval.invalid/{r['id']}",
            title=r["title"], content=r["content"],
            published_at=datetime.fromisoformat(r["published"]).replace(tzinfo=timezone.utc),
        )
        for r in rows
    ]
    return intents, rows, items


def ndcg(ranked: list[str], grades: dict[str, int], k: int = 10) -> float:
    dcg = sum((2 ** grades.get(i, 0) - 1) / math.log2(n + 2) for n, i in enumerate(ranked[:k]))
    ideal = sorted(grades.values(), reverse=True)[:k]
    idcg = sum((2 ** g - 1) / math.log2(n + 2) for n, g in enumerate(ideal))
    return dcg / idcg if idcg else 0.0


def report(name: str, intent_id: str, ranked: list[str], rows: list[dict]) -> dict:
    grades = {r["id"]: r["labels"].get(intent_id, 0) for r in rows}
    bad = {r["id"] for r in rows if {"adversarial", "popular-low-value"} & set(r["tags"])}
    top5 = ranked[:5]
    return {
        "ranker": name,
        "intention": intent_id,
        "ndcg@10": round(ndcg(ranked, grades), 3),
        "p@5": round(sum(1 for i in top5 if grades.get(i, 0) >= 2) / 5, 2),
        "bad_in_top5": sorted(bad & set(top5)),
    }


async def main(corpus: Path, use_llm: bool):
    intents, rows, items = load(corpus)
    out = []
    for it in intents:
        base = keyword_baseline(it["intention"], it["focus"], items)
        out.append(report("keyword", it["id"], [s.item_id for s in base], rows))
        if use_llm:
            from .http import HttpxFetcher

            f = HttpxFetcher(timeout=120)
            run = await rank_with_openrouter(
                f, os.environ["OPENROUTER_API_KEY"],
                os.environ.get("OPENROUTER_MODEL", "deepseek/deepseek-v4.1-flash-1214"),
                it["intention"], it["focus"], it["deprioritize"], items,
            )
            await f.aclose()
            ranked = [c.id for c in sorted(run.report.accepted, key=lambda c: c.relevance + c.usefulness, reverse=True)]
            r = report("llm", it["id"], ranked, rows)
            r.update(invalid_ids=run.report.unknown_ids, schema_error=run.report.schema_error,
                     tokens=[run.prompt_tokens, run.completion_tokens], cost_usd=run.cost_usd)
            out.append(r)
    for r in out:
        print(json.dumps(r))


if __name__ == "__main__":
    from .envfile import load_env

    load_env()
    p = argparse.ArgumentParser()
    p.add_argument("corpus", type=Path)
    p.add_argument("--llm", action="store_true")
    a = p.parse_args()
    asyncio.run(main(a.corpus, a.llm))
