# Rule kinds of `python3 qa.py proxy rule add` (build step 8)

| Kind | Proxyman tool | Options | What the app gets | Data mode | Effect in the proof |
| --- | --- | --- | --- | --- | --- |
| `map` | Map Local | exact `--url`, `--method`, `--body-file payloads/mocked/<s>.json`, `--status` (200) | the payload, without the server | Mocked FE | a handled flow with the status |
| `patch` | Scripting | exact `--url`, `--method`, `--pointer`, `--op set\|remove`, `--value '<json>'`, `--shape-change` | the real response with one subtree changed | Mocked FE | the `X-QA-Mock` mark and the new value read back from the recorded body |
| `status` | Map Local | `--status`, `--body-file` (default `{}`) | that status and body, without the server | Mocked FE | a handled flow with the status |
| `once` | Scripting | `--status`, `--body-file` | the first matching request gets the error, later ones pass; `rule on` re-arms it | Mocked FE | the mark and the status |
| `block` | Block List | `--url` pattern | a dropped connection (status 999) | Live | a handled flow with status 999 |
| `delay` | Scripting | `--delay-ms` (100 to 25000), optional `--status` | the response held that long (a loading state), or then the error | Live, Mocked FE with a status | the mark |
| `network` | Network Conditions | `--url https://<host>`, `--profile` | every request to the host throttled (3g, very_bad_network, 100_percent_loss ...) | Live | the host's flows while the rule was on |

## Which kind

- An error the frontend must handle (5xx, 4xx, a timeout-like delay): `status`, or `once` when a retry must succeed.
- A data state live data cannot give (empty list, a long text, a boundary value, a flag): `patch` when the app calls
  the endpoint and the server answers; `map` with a payload when the server is unavailable (`env_dependencies` mode
  `proxyman_mock` or `unavailable`) or the answer must be fixed for repeats.
- A loading state: `delay`. No connection to one service: `block`. A slow or lossy network: `network`.
- The phone's own offline mode (airplane mode) is a device condition (`device_conditions.py`), not a Proxyman rule.

## Facts of the step 8 live check (Proxyman 26.6.1)

- Map Local and Scripting match the URL exactly: the full query string in the rule's order (a reordered, extra or
  missing parameter does not match), the method, no subpaths unless `include_paths`; a URL without a query matches only
  requests without one. A trailing `*` matches any query, so exact kinds refuse it.
- Switching a rule on or off acts at once. In one pass a fresh Map Local rule did not answer at all; the proof (zero
  handled flows) is what catches such a miss.
- A Scripting rule sees `request.method`, `request.path` (without the query) and `request.queries`; headers it sets
  reach the app; Proxyman records the changed body, so `query_flow_body` reads back what the app received.
- `await sleep(ms)` holds a response; creating a Scripting rule switches the Scripting tool on.
- A Network Condition keeps only the host of its URL, one is active at a time, and a flow detail names no rule for a
  throttled flow. On a 1 KB response: slow 0.41 s, 3g 0.66 s, very_bad_network 1.75 s, 100_percent_loss refused at
  once, against 0.27 s without the rule; a 100 KB response under 3g ended with Proxyman's 504 after 10 s.
- The tool notes of a flow detail hold local file paths (Map Local's "Map from: ..."): proofs never copy them.

## Payload meta file

`payloads/mocked/<scenario>.meta.json` holds the source (method, host, path, flow ID or `api`), the change (pointer,
operation, new value, JSON types before and after, the shape-change reason), the base and body hashes and how many
values were masked. It is what the report and the Verifier read; the body is for Proxyman.
