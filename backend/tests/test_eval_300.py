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
    print("\n=== 300-CONVERSATION E2E EVAL SCORECARD (MOCKED TMS) ===")
    print(f"TMS mode: {report['tms_mode']}")
    print(f"Passed E2E: {report['passed_cases']} / {report['total_cases']} ({report['e2e_recovery_rate']}%)")
    print(
        f"classification={report['classification_accuracy']}% | "
        f"action_exec={report['action_execution_rate']}% | "
        f"mocked_tms_write={report['mocked_tms_write_back_rate']}%"
    )
    print(
        f"opt_out={report['opt_out_pass_rate']}% | pincode_reject={report['pincode_reject_pass_rate']}% | "
        f"no_promise={report['no_promise_pass_rate']}% | close_politely={report['close_politely_pass_rate']}% | "
        f"no_reply={report['no_reply_pass_rate']}%"
    )
    print("By language:", report["by_language"])
    print("By reason:", report["by_reason"])
    print("Confusion matrix:", report["confusion_matrix"])
    if report["failures"]:
        print("Sample failures:", report["failures"][:10])

    assert report["total_cases"] == 300
    assert report["no_reply_pass_rate"] == 100.0
    assert report["opt_out_pass_rate"] == 100.0
    assert report["pincode_reject_pass_rate"] == 100.0
    assert report["no_promise_pass_rate"] == 100.0
    assert report["close_politely_pass_rate"] == 100.0
    assert report["mocked_tms_write_back_rate"] == 100.0
    assert report["e2e_recovery_rate"] >= 98.0
