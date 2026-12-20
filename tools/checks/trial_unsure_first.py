"""Trial: rank the repos waiting for Bolt so the ones the classifier is least sure about are judged first.

The current classifier (data/trial/classifier/model.joblib) scores every repo nobody has judged yet; the
list goes to data/trial/classifier/unsure_first.txt, most unsure first (a show chance near one half), the
surest last. Local Bolt's judge loop passes it to `necromancer classify --first`, so Bolt's verdicts land
where the classifier learns most from them (the owner chose this on 10 Dec 2026). Repos that arrive after
the list was written are judged after it, in id order. trial_rounds.py runs this after every retrain.

    python tools/checks/trial_unsure_first.py
"""
from __future__ import annotations

import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trial_classifier as tc  # noqa: E402
from trial_fixed_exam import load_model  # noqa: E402

OUT = tc.OUT_DIR / "unsure_first.txt"


def main() -> int:
    t0 = time.time()
    bundle = load_model(tc.MODEL_FILE)
    con = tc.connect_ro(tc.DB_PATH)
    try:
        names = [r["full_name"] for r in tc.query(
            con, "SELECT full_name FROM repos WHERE classified_by IS NULL AND coalesce(classify_attempts, 0) = 0")]
        rows, missing, skipped = tc._gather(bundle, con, names)
    finally:
        con.close()
    preds = tc.predict_rows(bundle, rows) if rows else []
    preds.sort(key=lambda p: p["confidence"])
    unsure = sum(not p["settled_at_leak5"] for p in preds)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(f"# {len(preds)} waiting repos, most unsure first; {unsure} below the safe line. Model "
                   f"{bundle['created']}, written {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC\n"
                   + "".join(p["repo"] + "\n" for p in preds), encoding="utf-8")
    tmp.replace(OUT)
    print(f"{datetime.now():%H:%M:%S} unsure-first list: {len(preds)} repos ranked ({unsure} below the safe line, "
          f"{len(skipped)} benchmark left out) in {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
