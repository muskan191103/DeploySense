def calculate(records: list[dict]) -> dict:
    n = len(records)
    correct = sum(r["expected_category"] == r["predicted_category"] for r in records)
    labels = sorted({r["expected_category"] for r in records} | {r["predicted_category"] for r in records})
    confusion = {actual: {pred: 0 for pred in labels} for actual in labels}
    for r in records:
        confusion[r["expected_category"]][r["predicted_category"]] += 1
    times = [r for r in records if r.get("manual_seconds") and r.get("assisted_seconds") is not None]
    reductions = [((r["manual_seconds"] - r["assisted_seconds"]) / r["manual_seconds"]) * 100 for r in times]
    return {"sample_count": n, "accuracy": correct / n if n else None, "confusion_matrix": confusion,
            "mean_time_reduction_percent": sum(reductions) / len(reductions) if reductions else None,
            "time_sample_count": len(times), "records": records}
