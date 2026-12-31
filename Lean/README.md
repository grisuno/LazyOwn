# Lean kernel for testme laws

Vendored from the upstream [testme](https://github.com/grisuno/testme) project so
`tests/test_testme_laws.py` and `tests/test_testme_law_imports.py` can verify
formal laws without an external checkout.

- `lean-toolchain` pins `leanprover/lean4:v4.36.0`.
- `lake build` is idempotent; `Lean/.lake/` is ignored.
- `tests/_testme_laws.py` points `TESTME_LEAN_DIR` at this directory.
