# Prompt boundary remediation check

Run from `backend/` with the backend directory on PYTHONPATH.

```sh
python evaluation/final-quality/v1/measure.py review-v2
python evaluation/final-quality/v1/measure.py review-v3
python evaluation/final-quality/remediation-v1/verify.py
```

The first two commands invoke the frozen, hash-verified evaluator and compare placement with the same mock prompt. The third also exercises the current production prompt version and verifies that each declared operation is extracted exactly once, carries document provenance, and appears in the framed input. It runs schema validation and deterministic plan compilation. Send output to a separate directory. Never replace the original benchmark files.

The original failing document case is now a targeted regression. Its new score gives no independent estimate of generalization. There are no human annotations or live model calls in these commands. The reference binding count uses curated CapabilityMaps. Full requirement recall, positive coverage recall and resistance to a real model obeying different attacks need separate labels and runs.
