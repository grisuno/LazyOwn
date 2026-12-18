# Parametrize corpus

Ground witnesses mined from the test suite's `@pytest.mark.parametrize`
tables by `scripts/parametrize_corpus.py` (regenerate with
`python scripts/parametrize_corpus.py`).

`parametrize_corpus.json` groups deduplicated `(args, path, expected)`
witnesses per qualified function. They serve two purposes:

- differential corpus: run a testme-extracted pure kernel against every
  witness and flag divergences from the shipped pytest expectations;
- candidate `ensures`: each witness is a concrete instance a proposed law
  must satisfy, and repeated shapes (round-trip, idempotence) suggest the
  universal property to prove.

Rows whose arguments or expectation are not fully literal are skipped
(`symbolic_rows` in the stats block); factory fixtures are resolved by the
next increment of the miner.
