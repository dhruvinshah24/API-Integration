# Phase 8.1 frozen PHP evidence corpus

The 14 synthetic cases were authored before parser execution at checkout
`af6b936f21a3e0de0baae3c17e2df1dc47625c4a`. They are separate from the Phase 6.1
benchmark. The source directory was
`%TEMP%\iap-phase81-baseline-_r0u1dv1`.

| Original path relative to that directory | Local copy | Original SHA-256 |
| --- | --- | --- |
| `inputs/**` | Same paths | Each digest is recorded under `input_hashes` in `gold.json` |
| `contract.json` | `contract.json` | `60198297696edc153558c04d13e4fecbd680e6d9a7108898f507a5d13505991e` |
| `gold.json` | `gold.json` | `e35df97901eac105e9f06b97c1cb799646b349011bd1a9a3bf9ebfbf3f0c0d4e` |
| `baseline.json` | `baseline.json` | `92ee969f6a51781ca7c632e2144af8d0bccf79990a2bad17eed3a0ffa9a92148` |
| `default-cap-control.json` | `default-cap-control.json` | `b9f3fec6808863cbb29f3f4ba439e0a22c0b70f337c7de9e4a914ed42087aa05` |
| `measure.py` | `original-measure.py.txt` | `a932d9c79a4f725ce8a9eff83eb2ca349a0116473c8cd2f78a0eaeccf680bd4d` |

From `backend`, with the backend environment active and the configured parser image built:

```shell
python -m evaluation.phase81.v1.measure --output phase81-80.json
python -m evaluation.phase81.v1.measure --record-cap 2000 --output phase81-2000.json
```

The replay verifies the frozen input hashes, validates the provenance of every generated
GapMatrix, and writes to a new path. `measure.py` uses the checkout's parser and matcher defaults.

## Pass 1 results

| Fact | Baseline (80-record cap) | Pass 1 (80-record cap) | Pass 1 (2,000-record cap) |
| --- | ---: | ---: | ---: |
| Outbound calls found | 13/14 | 13/14 | 14/14 |
| Exact target expressions among cases with a single expected expression | 10/12 | 11/12 | 12/12 |
| Config key linked to the consuming call | 0/1 | 1/1 | 1/1 |
| Correct positive header attributions across operations | 3/5 | 5/5 | 5/5 |
| Ambiguous origin left unresolved | 0/1 | 1/1 | 1/1 |
| Exact primary call anchors | 12/13 | 12/13 | 13/13 |
| GapMatrix provenance passes | 14/14 | 14/14 | 14/14 |

Case 02 recovers `services.basketpay.url` and the `/v1/orders` suffix. The declared setting
can be overridden at runtime, so the endpoint remains partial. Case 03 recovers
`X-Store-ID` and `Idempotency-Key`. Case 14 retains both candidate origins and requires
investigation. The wrong-method, wrong-host, inbound-only, and other-operation header
controls retain their earlier results. The low cap leaves case 13 undetermined. The
original 2,000-record control also found the fourteenth call.

The extra header hits are literal keys tied to the consuming request. They do not verify
runtime header values or idempotency semantics. Nested request fields, guard propagation,
and helper linkage remain out of scope for this pass.
