"""Accuracy check of the assistant on yes/no coverage questions (needs Ollama and the demo database).
Run:  .venv/bin/python tests/eval_assistant.py"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import rag  # noqa: E402

CASES = [("Is drunk driving covered?", "no"), ("I had no driving licence when I crashed. Will the claim be paid?", "no"),
         ("Is hailstorm damage covered?", "yes"), ("Is flood damage covered?", "yes"),
         ("Is collision with another car covered?", "yes"), ("Are worn out tyres covered?", "no"),
         ("Is fire damage covered?", "yes"), ("Does third party insurance pay for damage to my own car?", "no"),
         ("Is theft of my whole car covered?", "yes"), ("Is theft of a laptop left inside my car covered?", "no"),
         ("Is wear and tear covered?", "no"), ("Is a broken windshield from an accident covered?", "yes"),
         ("Can I claim on an expired policy?", "no"), ("Is racing covered?", "no")]
USER = {"role": "customer", "user_id": 1, "customer_id": 1, "name": "Rahul Sharma"}

correct = 0
for question, expected in CASES:
    text = ""                                       # score exactly what the customer would see
    for event in rag.answer(question, USER):
        if event["type"] == "token":
            text += event["text"]
        elif event["type"] == "replace":
            text = event["text"]
    found = re.match(r"\W*(yes|no)\b", text.lower())
    got = found[1] if found else "unclear"
    correct += got == expected
    print("      " + text.replace("\n", " ")[:170]) if "-v" in sys.argv else None
    print(f"{'ok  ' if got == expected else 'FAIL'} expected {expected:3} got {got:7} {question}")
print(f"\n{correct}/{len(CASES)} correct with {rag.LLM_MODEL}")
