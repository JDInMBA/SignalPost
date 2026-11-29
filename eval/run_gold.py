"""Run the agent over the gold set with the registry website hidden.

Hiding is done at the identity-gate boundary rather than by editing the registry
response, so every other registry signal (e-mail, phone, address, former names)
stays exactly as it is in production. Only the single labelled field disappears.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from signalpost.batch import BatchConfig, run_batch  # noqa: E402
from signalpost import pipeline as pipeline_module   # noqa: E402


def hide_registry_website() -> None:
    """Patch every path that can reach the labelled field, so the measurement is
    discovery and not field-copying.

    Three paths read it. Candidate generation reads the flat entity view. The
    registry-declared fallback reads the registry claim directly and publishes
    the filed website as a site the agent never opened - correct in production,
    but in this evaluation it hands over the answer being measured. Patching only
    the first left 39 of 98 publications in a 110-company run coming straight
    from the label, which turned a discovery score into a copy score.

    The third is the homepage a company declares on its own Nav advertisement.
    That is a genuinely separate filing, in a different system, and it diverges
    often enough to be worth having in production: one bus company declares the
    manufacturer's dealer page, several declare a careers subdomain. But where
    it agrees with the registry it is the same declaration arriving by another
    route, and this measurement is meant to say whether the agent can find a
    company's site without being told it. So it is hidden here as well, and what
    the channel is worth in production is reported separately, against coverage
    rather than against a label.
    """
    original_view = pipeline_module.Pipeline._entity_view

    def patched_view(self, env):  # noqa: ANN001
        view = original_view(self, env)
        view["website"] = None
        return view

    pipeline_module.Pipeline._entity_view = patched_view
    pipeline_module.Pipeline._registry_declared_site = staticmethod(
        lambda env, attempts=None: None)

    original_website = pipeline_module.Pipeline._website

    def patched_website(self, env, org, strategies, *, job_homepages=None):  # noqa: ANN001
        return original_website(self, env, org, strategies, job_homepages=None)

    pipeline_module.Pipeline._website = patched_website


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gold", default="eval/gold_development.jsonl")
    ap.add_argument("--output", default="out/gold-envelopes.jsonl")
    ap.add_argument("--report", default="out/gold-run-report.json")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--max-candidates", type=int, default=5)
    ap.add_argument("--keep-website", action="store_true",
                    help="do not hide the registry website (control run)")
    args = ap.parse_args()

    if not args.keep_website:
        hide_registry_website()
        print("[eval] registry website hidden from discovery and from the "
              "registry-declared fallback", file=sys.stderr)

    result = run_batch(BatchConfig(
        organisations=args.gold, output=args.output, run_id="gold-eval",
        report=args.report, workers=args.workers, enable_jobs=False,
        max_candidates=args.max_candidates, timeout=10.0, per_host_delay=0.3,
    ))
    print(json.dumps({"envelopes": result.envelopes_written,
                      "runtime_s": result.report.get("runtime_seconds"),
                      "requests": result.report.get("requests")}, indent=1), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
