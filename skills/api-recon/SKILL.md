---
name: api-recon
description: Authorized API and SPA reconnaissance: discover endpoints, frontend routes, parameters, methods and UI trigger points without exploitation.
---

# API Recon

Stay inside written scope. This skill maps the API surface; it does not exploit, brute-force, or modify backend data.

## Phases

1. Classify the target as SPA or MPA and create one output directory for artifacts.
2. Fetch entry HTML and static assets; harvest endpoint paths from manifests, lazy chunks and source maps with scripts, not by reading huge bundles into context.
3. Extract candidate parameters and classify required/optional from UI bindings, validation rules and multi-sample diffs.
4. For runtime discovery, use an authorized session or local mock responses to mount post-login views and record outbound requests only.
5. Merge static and runtime findings: method, path, parameters, response shape, auth requirement and trigger point.

## Outputs

- `api_static.txt`, `routes.txt`, `js/` for static discovery.
- `param_samples.json`, `params_merged.json` for parameters.
- Asset rows through `record_asset` / scan ingest for every discovered service, URL and endpoint.

## Discipline

- Do not repeat the same failed grep more than twice; change method or inspect evidence.
- Do not claim coverage complete until static, runtime and parameter matrices are recorded.
- Record negative/uncovered areas with `record_coverage` and `observation_scope.untested_dimensions`.
