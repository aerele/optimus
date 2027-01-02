# `sign_blob` and `unsign_blob`: HMAC envelope versioning

`optimus.session.sign_blob` and `unsign_blob` protect opaque payloads with a 32-byte HMAC-SHA256 signature. At present the payloads are pickled pyinstrument trees, but the API takes bytes and returns bytes. `unsign_blob` rejects a changed payload, so analyze does not unpickle that payload.

The signature does not protect Redis. Frappe stores each cache value as a pickle, and `frappe.cache.get_value` unpickles it before `unsign_blob` runs. Thus an attacker who can write raw data to Redis can run code, with or without the signature. Keep Redis private.

This protection needs an `encryption_key` in the site configuration. Without it, `sign_blob` returns the raw payload, and analyze accepts unsigned trees by default. The setting `optimus_allow_unsigned_pickles` also permits an unsigned read.

v0.12.14 added a 1-byte **scheme version** marker between the signature and the payload. It is the extension point for future changes of the signing scheme. This document gives the design of future schemes, their compatibility matrix and the canary tests that lock the contract.

## Current shape (scheme v1, v0.12.14+)

```
[32-byte HMAC-SHA256(\x01 + payload)] + [\x01] + [payload bytes]
└────────────── 32 ──────────────────┘   └ 1 ┘   └── len(payload) ─┘
```

The HMAC covers the 1-byte version marker AND the payload. Thus a changed marker causes an HMAC mismatch, and `unsign_blob` returns `None`.

## Pre-v0.12.14 shape (scheme v0, legacy)

```
[32-byte HMAC-SHA256(payload)] + [payload bytes]
└────────── 32 ──────────────┘   └── len(payload) ─┘
```

This shape has no version marker. The HMAC covers only the payload.

## Backward-compat read path

`unsign_blob` (v0.12.14+) does ONE HMAC check. Then it reads the first byte of the body:

* The HMAC passes and `body[0] == \x01`: the blob is v1. The function removes the marker and returns `body[1:]`.
* The HMAC passes and `body[0] != \x01`: the blob is a v0 legacy blob. The function returns `body`.
* The HMAC does not match: the function returns `None`.

The function also returns `None` for input that is not bytes or is shorter than 32 bytes.

One HMAC step is sufficient for both shapes. For v1, the HMAC covers `\x01 + payload`, and that is the full body. For v0, the HMAC covers the payload, and the body is the payload.

### Why `\x01` for the marker

At present pickle is the only producer of `sign_blob` payloads. Pickle never uses `\x01` as a first opcode:

* Pickle protocols 2-5 start with `\x80` (PROTO opcode).
* Pickle protocol 0 starts with printable ASCII opcodes (`(`, `c`, `[`, etc.).

Thus a legacy pickle payload from before v0.12.14 cannot start the v1 strip branch in `unsign_blob` by accident. Future producers (msgpack, JSON, raw binary) must not use `\x01` as a first byte. See the producer compatibility table below.

### Producer compatibility table

| Producer | First-byte set | Safe for v0 detection? |
|---|---|---|
| Pickle protocol 0 | Printable ASCII opcodes | Yes |
| Pickle protocol 2-5 | `\x80` | Yes |
| msgpack (positive fixint) | `\x00`-`\x7f`: **collides with `\x01`** | NO (write through v1 path) |
| msgpack (map fixmap) | `\x80`-`\x8f` | Yes |
| JSON (top-level dict) | `{` (`\x7b`) | Yes |
| JSON (top-level list) | `[` (`\x5b`) | Yes |
| Raw bytes | arbitrary | NO if `\x01` is allowed |

If a new producer needs a first byte of `\x01`, it MUST be wrapped in v1 (or later). Never send it through the v0 legacy path. At present only pickle produces payloads, and it never collides.

## Future schemes (extension points)

### Scheme v2: HMAC-SHA512 (hypothetical)

**When to bump**: increase the scheme version if one of these occurs:

* A credible cryptanalysis result against SHA-256 in the HMAC-style construction.
* A regulatory requirement of a customer (FIPS 140-3 compliance, post-quantum readiness).

```
[64-byte HMAC-SHA512(\x02 + payload)] + [\x02] + [payload bytes]
└────────────── 64 ──────────────────┘   └ 1 ┘   └── len(payload) ─┘
```

**The signature length changes from 32 to 64 bytes.** This breaks the prefix-length assumption in `unsign_blob`. The sketch below solves this with two checks.

First, it checks the 32-byte SHA-256 signature. It accepts a body that starts with `\x01` (v1) or that has no scheme marker (v0). If that check does not give a result, it checks the 64-byte SHA-512 signature for a `\x02` body. Both checks are fast, and v0 and v1 blobs stay compatible.

**Implementation sketch**:

```python
_HMAC_SCHEME_V1 = 0x01
_HMAC_SCHEME_V2 = 0x02

def unsign_blob(signed):
    # v0 / v1 path (32-byte SHA-256 sig)
    if len(signed) >= 32:
        sig32, body32 = signed[:32], signed[32:]
        expected32 = hmac.new(secret, body32, hashlib.sha256).digest()
        if hmac.compare_digest(sig32, expected32):
            if body32 and body32[0] == _HMAC_SCHEME_V1:
                return body32[1:]
            # v0: the body byte must NOT be a future-scheme marker
            if not body32 or body32[0] not in (_HMAC_SCHEME_V2,):
                return body32
    # v2 path (64-byte SHA-512 sig)
    if len(signed) >= 64:
        sig64, body64 = signed[:64], signed[64:]
        expected64 = hmac.new(secret, body64, hashlib.sha512).digest()
        if hmac.compare_digest(sig64, expected64):
            if body64 and body64[0] == _HMAC_SCHEME_V2:
                return body64[1:]
    return None
```

The `not in (_HMAC_SCHEME_V2,)` guard in the v0 branch stops an attacker who makes a v0-shaped blob with a body that starts with `\x02`. Without the guard, the reader could accept an unsigned `\x02 + malicious_payload` as a v0 blob. The HMAC check over `body` already rejects a forged blob, but the guard adds defence in depth.

### Scheme v3: AES-SIV authenticated encryption (hypothetical)

**When to bump**: the operator wants to encrypt the payload at rest in Redis, not only to authenticate it. AES-SIV is the deterministic-encryption variant that needs no nonce. It fits the pattern "stash this blob, retrieve later, possibly multiple times".

```
[32-byte AES-SIV tag] + [\x03] + [AES-SIV-encrypted(payload)]
└────────── 32 ─────┘   └ 1 ┘   └── len(payload) ─┘
```

The envelope has the same shape as v1 (32-byte prefix, marker, body). But the body is encrypted, and the prefix is the SIV tag, not an HMAC. The reader uses the SIV `decrypt-and-verify` API, which returns `None` or raises an error if the tag does not match. Backward compatibility uses the same method: try v1 first, then v3. The marker bytes differ.

### Scheme v4+: key rotation

In a key rotation, the operator changes `encryption_key` and does not want to sign all blobs again at once. The marker can then hold a key-id bit:

```
[v_marker = 0x04..0x07] [4-bit key_id]
```

The reader examines the low bits of the marker to select the secret. The operator drives this extension. It needs support in `_hmac_secret` (one secret for each key id). It is out of scope for the v0.12.14 baseline.

## Canary tests

`optimus/tests/test_hmac_envelope_versioning.py` (v0.12.14) has these test classes:

* `TestSignUnsignRoundTrip` (2 tests): the v1 round trip and the empty payload.
* `TestLegacyShapeBackwardCompat` (1 test, 2 cases): v0 blobs from before v0.12.14 still verify. One case uses a plain payload. The other case uses a payload whose first byte is a pickle opcode (`\x80`). Thus the legacy pickle-first-byte shape stays pinned.
* `TestNewShapeByteLayout` (1 test): it locks the byte layout (`32 + 1 + len(payload)`).
* `TestTamperingDetection` (3 tests): a changed signature, version byte or payload returns `None`.
* `TestEdgeCases` (4 tests): input that is too short, input that is not bytes, `sign_blob` rejection of non-bytes, and the pass-through without a secret.

The file has 11 tests, which collect as 12 cases.

A future scheme v2 change adds `TestSchemeV2RoundTrip` + `TestV0V1V2Coexistence` + `TestV1ReaderRejectsV2Blob`. The v1 reader must NOT verify the SHA-256 of `body64` in a v2 blob. That check fails anyway, because the lengths differ. The current tests stay green, because v0 and v1 compatibility is permanent.

## Operator notes

### Find which scheme a blob uses

The shape of a blob in Redis shows the scheme:

```python
from optimus import redis_keys

raw = frappe.cache.get_value(redis_keys.tree(recording_uuid))
if raw is None:
    scheme = "none"  # not stored, or expired
elif len(raw) < 33:
    scheme = "v0"  # or corrupt
elif raw[32] == 0x01:
    scheme = "v1"
elif raw[32] == 0x02:
    scheme = "v2 (hypothetical)"
else:
    scheme = "v0 (legacy)"
```

The only signed blobs are in `profiler:tree:<recording_uuid>`. A blob that Optimus wrote without an `encryption_key` has no signature, so this method does not apply to it.

### Force a new signature

There is no inline migration. The change from v0 to v1 happens when workers write new blobs after the upgrade. `unsign_blob` reads old blobs with no time limit, because the v0 branch is permanent compatibility. Tree blobs in Redis expire after 6 hours.

If an operator must sign the blobs again for compliance, do these steps:

1. Read every signed blob.
2. Call `unsign_blob` to get the payload.
3. Call `sign_blob` to make a blob with the new scheme.
4. Write the blob back.

The daily janitor cron could do this automatically as one pass after a scheme change, but v1 does not include it. A future scheme v2 change must add the janitor part with the scheme code.

## Out of scope

* **Nonce-based authenticated encryption** (AES-GCM, ChaCha20-Poly1305): the reads of these blobs are deterministic. A nonce for each blob needs more state (a per-key counter, a random nonce for each payload written beside it, etc.). AES-SIV (scheme v3) is the natural fit.
* **Per-payload-shape versioning**: the v0.12.0 `wrap_value` envelope does this (see `docs/REDIS-SCHEMA.md`). The HMAC scheme version is about the SIGNING scheme. The payload version is about the PAYLOAD shape. Both can change independently. The tree blob does not use `wrap_value` at present.
* **Asymmetric signatures** (Ed25519, etc.): the shared secret between processes fits the symmetric design of HMAC. Asymmetric keys would need two separate workflows (a signing-key process and a verifying-key process). That is too much for the trust model inside one bench.

## See also

* `optimus/session.py:sign_blob` / `unsign_blob`: the implementation.
* `optimus/tests/test_hmac_envelope_versioning.py`: the canary test suite.
* `docs/REDIS-SCHEMA.md`: the value-shape envelope (a different concern, one layer up).
* CHANGELOG.md v0.12.14: the release entry.
