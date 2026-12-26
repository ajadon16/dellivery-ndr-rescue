from pathlib import Path
import pytest

from app.eval_harness import run_eval_on_file

# Locate supplied pilot conversations outside the repo (never committed!)
CANDIDATE_PATHS = [
    Path("data/raw/sample_conversations.jsonl"),
    Path(r"C:\Users\KIIT0001\.gemini\antigravity\brain\bbcab919-3de5-4b7d-acc2-306044b51bd4\scratch\dellivery_pack\sample_conversations.jsonl"),
]


def test_full_300_gold_conversations_eval():
    dataset = next((p for p in CANDIDATE_PATHS if p.exists()), None)
    if dataset is None:
        pytest.skip("sample_conversations.jsonl not present on this machine")

    report = run_eval_on_file(dataset)
    print("\n=== 300-CONVERSATION EVAL SCORECARD ===")
    print(f"Passed: {report['passed_cases']} / {report['total_cases']} ({report['action_accuracy']}%)")
    print(f"opt_out: {report['opt_out_pass_rate']}% | pincode_reject: {report['pincode_reject_pass_rate']}% | no_promise: {report['no_promise_pass_rate']}% | close_politely: {report['close_politely_pass_rate']}%")
    print("By action:", report["by_action"])
    print("By language:", report["by_language"])
    if report["failures"]:
        print("Sample failures:", report["failures"][:10])

    assert report["total_cases"] == 300
    assert report["opt_out_pass_rate"] == 100.0
    assert report["pincode_reject_pass_rate"] == 100.0
    assert report["no_promise_pass_rate"] == 100.0
    assert report["close_politely_pass_rate"] == 100.0
    assert report["action_accuracy"] >= 98.0
