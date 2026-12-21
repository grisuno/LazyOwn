# Vendored kyber-py fallback

`modules/beacon_protocol.py` uses `cryptography`'s native ML-KEM-768 when
available (cryptography >= 49 / OpenSSL 3.5). Older runtime environments
ship cryptography 44 without ML-KEM, so this directory vendors
[`kyber-py` 1.2.0](https://github.com/GiacomoPope/kyber-py) as a pure-Python
FIPS 203 fallback. The code is dual-licensed MIT / Apache-2.0; see
`kyber_py/LICENSE`.
