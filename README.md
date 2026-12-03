# Cloudflare Infrastructure Access alpha reproducer

> [!IMPORTANT]
> **Latest Wrangler upload blocked: HTTP 400 / Cloudflare error `10021`**
>
> Adding Connectivity Directory Admin changed the response from `403 / 10196` to [`400 / 10021` (Worker validation)](https://developers.cloudflare.com/workers/observability/errors/#validation-errors-10021). Cloudflare confirmed that the account's alpha flag is enabled. The [Wrangler run](https://github.com/nikolanovoselec/cloudflare-infra-access/actions/runs/47072596113) did not retain the validation detail or upload Ray. No Worker was created.

**Reproducer:** [Wrangler manifest](wrangler.jsonc) · [Worker entry point](worker.mjs) · [Container TCP probe](probe.mjs) · [REST uploader used in CI](run_once.py)

The failing REST run used `run_once.py`, not Wrangler. Its `cloudflare-alpha-evidence` artifact includes the exact upload-mode `metadata.safe.json`. To compare with the CLI, select `wrangler` in Actions: it uses the checked-in manifest, disables Container rollout, and retires the temporary Worker after the attempt. The Wrangler artifact records upload response codes, Ray and timestamp when available, and recognized validation categories without publishing the raw trace.

## Intended SSH experience

With Cloudflare One connected and the hostname route and Access policy already configured, the user runs `ssh -p 22 abc` (or just `ssh abc` for port 22). They do not enter Cloudflare target, network, application, or policy IDs, or type their WARP identity into the app. Cloudflare evaluates the connection against the configured routing and policy.

For a hosted container, the alpha example gets the signed-in user's email from verified Access claims and passes it to `newFetcher(email)` on the Worker side. That is not a user input. This repository has not verified the full hostname-based SSH flow from a container; its automated TCP probe checks only a greeting at one fixed IP.

## Run the diagnostic

1. In **Settings → Secrets and variables → Actions**, set **`CLOUDFLARE_ACCOUNT_ID`** to the 32-character hexadecimal test account ID and **`CLOUDFLARE_API_TOKEN`** to a dedicated, short-lived token restricted to that account. Do not paste the token into an issue, commit, or chat. The managed session credential from the original attempt is not portable to GitHub Actions.
2. In **Actions → Test VPC Identity Alpha Upload and Container TCP**, select **Run workflow** on `main`. Choose `upload` first. The `runtime` option is a maintainer-only CI check, not the user SSH flow. Run it only after upload succeeds and only with the approved test fixture configured. Pushes run mocked tests only; each manual run attempts at most one multipart upload.
3. Open **diagnose → Run selected Cloudflare diagnostic**. The log shows each stage, HTTP status, Cloudflare error code and allowlisted message (including `10015`), CF Ray and timestamp. Runtime results and cleanup proof are reported separately. Share the run link or the `cloudflare-alpha-evidence` artifact. Neither includes the account ID or token. Check cleanup status if the job fails or is interrupted; the run records the generated resource names. Revoke the dedicated token after diagnosis.

| Mode | What it does |
|---|---|
| `upload` (default) | Uploads the Worker with the alpha binding and Container DO declaration, without enabling a URL, creating a Container app, or calling Zero Trust. Verifies URL state and retires the Worker after the test. |
| `wrangler` | Runs `wrangler deploy` with the same alpha binding and `--containers-rollout none`. No public endpoint, Container app rollout, or SSH test. |
| `runtime` | Checks the existing fixed Infrastructure target, app and policy. If the fresh upload is admitted, associates one temporary Container app, enables a short-lived protected endpoint, runs one bounded TCP probe, and verifies retirement of both resources. No policy or routing writes. |

Scope the token to the test account only. Keep write access restricted to people trusted to modify workflows using the deployment token. The repository owner can dispatch the run and share the result.

## Optional CI fixture (maintainers only)

GitHub Actions has no signed-in Cloudflare One user from whom it can derive an identity. For the optional `runtime` check, the maintainer provisions `CLOUDFLARE_RUNTIME_CONFIG` with an approved fixed identity, private IP and existing target/policy references. The runner checks that the fixture still matches before it sends traffic. This secret is not needed for `upload` or for ordinary SSH over Cloudflare One. The runner does not create or modify policy.

## API token permissions

| Cloudflare account permission | Level | Mode |
|---|---|---|
| Workers Scripts | Edit | `upload`, `wrangler`, `runtime` |
| Connectivity Directory | Bind (first grant to verify for `10196`) | `upload`, `wrangler`, `runtime` |
| Containers | Edit | `runtime` (app creation and cleanup) |
| Zero Trust | Read | `runtime` (target lookup) |
| Access: Apps and Policies | Read | `runtime` (app and policy lookup) |

For [`10196`](https://developers.cloudflare.com/workers-vpc/reference/troubleshooting/#error-10196-when-deploying-a-worker-with-a-vpc-binding), Cloudflare says the token creator needs the account role and the API token needs the matching permission. An SSO-group-only role may not be inherited. Check **Connectivity Directory Bind** on both. Cloudflare specifically documents **Admin** for direct `tunnel_id` bindings; this uses `cf1:network`. Bind is not yet verified to be sufficient for the identity alpha, and the tested token's actual grants were not recorded.

## Observed failure

| Attempt | UTC | Result | CF Ray |
|---|---|---|---|
| [GitHub Actions retry](https://github.com/nikolanovoselec/cloudflare-infra-access/actions/runs/47066272183) | 2026-12-03 08:25:07 | HTTP 403 / API error 10196 | `a6412dc8f917f290-IAD` |
| [GitHub Actions, prior public run](https://github.com/nikolanovoselec/cloudflare-infra-access/actions/runs/45603902182) | 2026-11-25 11:23:17 | HTTP 401 / API error 10015 | `a60047ca7ee1b9e3-IAD` |
| GitHub Actions, earlier upload-only run | 2026-11-25 11:03:20 | HTTP 401 / API error 10015 | `a6002a8dbb892d0a-IAD` |
| Standalone Container DO upload | 2026-11-25 10:37:06 | HTTP 401 / API error 10015 | `a6000425fac4323a-ATH` |

The code and workflow were unchanged between the two public runs. The earlier `10015` response said: “You do not have access to use Workers VPC Gateway Identity. Please ensure it is enabled. If you are an Enterprise user, reach out to your account team.”

All attempts stopped at upload. The latest GitHub run verified the Worker was absent both before and after the request (HTTP 404 / API error 10007). No Container app was created, no endpoint was enabled and no runtime traffic was sent. The latest run retained `10196` but no response message. Can Cloudflare use the latest Ray to confirm which role or token permission check denied the upload?

## Upload shape

The multipart request uses compatibility date `2026-07-09`, flags `nodejs_compat` and `experimental`, and a dedicated SQLite Container Durable Object. In the Workers API metadata, the alpha binding is a top-level `bindings` entry (equivalent to `unsafe.bindings` in the [pinned Wrangler reference](https://github.com/nouvellonsteph/claudeflare-code/blob/8ea3267a37964cbb4515a849ab92e09a04fa9567/wrangler.jsonc)):

```json
{"name":"GATEWAY_IDENTITY","type":"vpc_network","network_id":"cf1:network","identity":"runtime-email-alpha"}
```

In `upload` mode the HTTP handler has no probe credentials and denies all requests. In `runtime` mode the runner verifies the configured, fixed account resources before uploading and will stop if the target or Access policy no longer matches. The runner generates a five-minute bearer in memory, stores only its digest in the temporary Worker, verifies an unauthenticated request is rejected, then calls the endpoint once. The Container DO passes the bound fetcher to native `interceptOutboundTcp` before startup, leaves direct internet disabled and reads only whether the fixed private service returns an SSH identification line. It does not log in, run commands, accept caller-supplied targets, or fall back to direct TCP.

Upload success proves admission only. Runtime success means registration, TCP connectivity, an SSH greeting, container shutdown and resource cleanup were reported. It does not prove SSH authentication, device posture, or the identity recorded by Gateway. Correlate the run timestamp with Gateway logs to check identity and policy separately.
