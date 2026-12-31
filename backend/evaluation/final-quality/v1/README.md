# Final quality v1

Frozen synthetic fixtures for operation-specific context and planning safety. The observations are curated PHP CapabilityMaps, not an evaluation of PHP parsing. The evaluator constructs and parses an OpenAPI contract, runs the production matcher and planned context builder, then validates the offline mock and compiles its draft. Gold defines an operation and one observable property per case. Development and holdout cases use separate fixture IDs. Reproducibility and safety checks are separate from the targeted context controls.

`passed_control` covers the case-specific context check, excluding negative cases measured through `false_covered`. `unknown_scope` counts compiled scopes outside the one authored file and symbol. `structured_valid` checks the mock protocol, not live reasoning. Deferral, runtime claims, provider failure, complete schema interpretation and attacks require separate regression tests. The document and source instruction cases check the prompt trust boundary, not proof against a live model attack.

Run from `backend` with that directory on PYTHONPATH and pass `legacy` or `review-v2` to `evaluation/final-quality/v1/measure.py`. Write reports outside the frozen directory. Cases and expectations are authored before running the profiles. Do not revise the holdout in response to tuning.
