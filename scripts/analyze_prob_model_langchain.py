#!/usr/bin/env python3
"""
Use LangChain + OpenAI to analyze offline prob-connect evaluation artifacts.

The script reads data/evaluation/* produced by evaluate_probabilistic_model.py
and writes data/evaluation/prob_model_langchain_analysis.json. It does not run
the prediction pipeline or write to production systems.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVAL_DIR = REPO_ROOT / "data" / "evaluation"


class ProbModelAnalysis(BaseModel):
    summary: str = Field(description="Summary of probabilistic model performance")
    likely_formula_issues: list[str] = Field(
        description="Likely issues in the current formula or weighting"
    )
    false_positive_patterns: list[str] = Field(
        description="Patterns in high-probability predictions that did not connect"
    )
    false_negative_patterns: list[str] = Field(
        description="Patterns in low-probability predictions that did connect"
    )
    recommended_feature_adjustments: list[str] = Field(
        description="Recommended feature, weight, formula, or segmentation adjustments"
    )
    threshold_recommendations: list[str] = Field(
        description="Threshold recommendations for precision/recall tradeoffs"
    )
    experiments_to_run: list[str] = Field(
        description="Concrete offline experiments to run next"
    )


def load_env() -> None:
    env_path = REPO_ROOT / ".env"
    if not env_path.exists():
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(env_path)


def read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def read_csv_sample(path: Path, n: int) -> list[dict[str, Any]]:
    if not path.exists():
        return []

    try:
        import pandas as pd
    except ImportError:
        with path.open("r", encoding="utf-8") as file:
            return list(csv.DictReader(file))[:n]

    return pd.read_csv(path).head(n).to_dict(orient="records")


def require_eval_inputs(eval_dir: Path) -> None:
    required = [
        eval_dir / "metrics.json",
        eval_dir / "false_positives.csv",
        eval_dir / "false_negatives.csv",
        eval_dir / "predictions_sample.csv",
    ]
    missing = [path for path in required if not path.exists()]
    if missing:
        missing_list = ", ".join(str(path) for path in missing)
        raise FileNotFoundError(
            "Missing evaluation artifacts. Run `make evaluate-prob-model` first. "
            f"Missing: {missing_list}"
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze prob-connect evaluation artifacts with LangChain."
    )
    parser.add_argument(
        "--eval-dir",
        default=str(DEFAULT_EVAL_DIR),
        help="Directory containing metrics.json and error CSVs.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="OpenAI model name for ChatOpenAI.",
    )
    parser.add_argument(
        "--sample-size",
        type=int,
        default=100,
        help="Rows to include from each CSV artifact.",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Output JSON path. Defaults to eval-dir/prob_model_langchain_analysis.json.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    load_env()

    eval_dir = Path(args.eval_dir)
    require_eval_inputs(eval_dir)

    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY is not set. Add it to .env or your shell.")

    try:
        from langchain_openai import ChatOpenAI
    except ImportError as exc:
        raise RuntimeError(
            "langchain-openai is required. Run: pip install -r backend/requirements.txt"
        ) from exc

    metrics = read_json(eval_dir / "metrics.json")
    false_positives = read_csv_sample(eval_dir / "false_positives.csv", args.sample_size)
    false_negatives = read_csv_sample(eval_dir / "false_negatives.csv", args.sample_size)
    sample_predictions = read_csv_sample(
        eval_dir / "predictions_sample.csv",
        args.sample_size,
    )

    model = args.model or os.getenv("OPENAI_MODEL", "gpt-4.1")
    llm = ChatOpenAI(model=model, temperature=0)
    analyzer = llm.with_structured_output(ProbModelAnalysis)

    prompt = f"""
You are an ML engineer specializing in probabilistic models and mobility
operations.

Context:
prob-connect predicts the hourly connection probability for each ECR driver.
The current system is a handcrafted probabilistic model, not a trained ML
replacement. The goal is to improve the existing formula, features, weights,
segmentation, and thresholds before proposing any ML replacement.

Current model sketch:
- Base probability is built from historical and recent connection counts by
  driver, weekday, context bucket, and hour.
- Sparse context buckets can fall back to broader buckets.
- The base probability is adjusted with recent rolling hourly behavior, tenure
  smoothing, and activity confidence for active/drifting/inactive drivers.
- Rain and live adjustments may exist elsewhere, but this evaluation uses the
  probability column named in metrics.json.

Objective:
Improve precision and recall for push notifications and supply planning while
keeping the current probabilistic model as the first optimization target.

Metrics:
{json.dumps(metrics, indent=2, ensure_ascii=False)}

False positives sample:
{json.dumps(false_positives, indent=2, ensure_ascii=False)}

False negatives sample:
{json.dumps(false_negatives, indent=2, ensure_ascii=False)}

Prediction sample:
{json.dumps(sample_predictions, indent=2, ensure_ascii=False)}

Analyze the current probabilistic model behavior. Recommend concrete
adjustments to the formula, features, weights, segmentation, or thresholds.
Do not recommend replacing the system with ML yet; focus first on improving
the existing probabilistic approach and on offline experiments that can be
re-evaluated with the same metrics.
"""

    result = analyzer.invoke(prompt)
    output_path = Path(args.output) if args.output else eval_dir / "prob_model_langchain_analysis.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as file:
        json.dump(result.model_dump(), file, indent=2, ensure_ascii=False)
        file.write("\n")

    print(json.dumps(result.model_dump(), indent=2, ensure_ascii=False))
    print(f"\nWrote LangChain analysis to {output_path}")


if __name__ == "__main__":
    main()
