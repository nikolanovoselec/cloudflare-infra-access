# Cloudflare Infrastructure Access alpha reproducer

> [!IMPORTANT]
> **Upload succeeds; runtime stops at the identity fetcher**
>
> [Wrangler upload](https://github.com/nikolanovoselec/cloudflare-infra-access/actions/runs/47074294006) returned HTTP 200 after removing only `experimental`. The alpha binding stayed unchanged. Upload Ray: `a64178e1eec1305e-IAD`.
>
> The [runtime probe](https://github.com/nikolanovoselec/cloudflare-infra-access/actions/runs/47078840758) also uploaded successfully. The authenticated request reached the Durable Object and returned HTTP 503 with `identity-fetcher-rejected` before any TCP registration. No WARP session attachment or SSH greeting was verified. Both temporary resources were deleted and verified absent. Probe Ray: `a641a1f10a71ae39-LAX` · 2026-12-03 09:44:25 UTC.

**Reproducer:** [Wrangler manifest](wrangler.jsonc) · [Worker entry point](worker.mjs) · [Container TCP probe](probe.mjs) · [REST uploader used in CI](run_once.py)

The failing REST run used `run_once.py`, not Wrangler. Its `cloudflare-alpha-evidence` artifact includes the exact upload-mode `metadata.safe.json`. To compare with the CLI, select `wrangler` in Actions: it uses the checked-in manifest, disables Container rollout, and retires the temporary Worker after the attempt. The Wrangler artifact records upload response codes, Ray and timestamp when available, and recognized validation categories without publishing the raw trace.

## Intended SSH experience

With Cloudflare One connected and the hostname route and Access policy already configured, the user runs `ssh -p 22 abc` (or just `ssh abc` for port 22). They do not enter Cloudflare target, network, application, or policy IDs, or type their WARP identity into the app. Cloudflare evaluates the connection against the configured routing and policy.

For a hosted container, the alpha example gets the signed-in user's email from verified Access claims and passes it to `newFetcher(email)` on the Worker side. That is not a user input. This repository has not verified the full hostname-based SSH flow from a container; its automated TCP probe checks only a greeting at one fixed IP.

## Run the diagnostic

1. In **Settings → Secrets and variables → Actions**, set **`CLOUDFLARE_ACCOUNT_ID`** to the 32-character hexadecimal test account ID and **`CLOUDFLARE_API_TOKEN`** to a dedicated, short-lived token restricted to that account. Do not paste the token into an issue, commit, or chat. The managed session credential from the original attempt is not portable to GitHub Actions.
2. In **Actions → Test VPC Identity Alpha Upload and Container TCP**, select **Run workflow** on `main`. Choose `wrangler` to reproduce the successful upload, or `upload` to try the original REST payload. The `runtime` option is a separate maintainer-only check and currently stops at the identity fetcher. Pushes run mocked tests only; each manual run attempts at most one multipart upload.
3. Open **diagnose → Run selected Cloudflare diagnostic**. The log shows each stage, HTTP status, Cloudflare error code and allowlisted message (including `10015`), CF Ray and timestamp. Runtime results and cleanup proof are reported separately. Share the run link or the `cloudflare-alpha-evidence` artifact. Neither includes the account ID or token. Check cleanup status if the job fails or is interrupted; the run records the generated resource names. Revoke the dedicated token after diagnosis.

| Mode | What it does |
|---|---|
| `upload` (default) | Uploads the Worker with the alpha binding and Container DO declaration, without enabling a URL, creating a Container app, or calling Zero Trust. Verifies URL state and retires the Worker after the test. |
| `wrangler` | Runs `wrangler deploy` with the same alpha binding and `--containers-rollout none`. No public endpoint, Container app rollout, or SSH test. |
| `preflight` | Reads the configured runtime target and policy and reports any mismatched settings without uploading or sending probe traffic. |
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
| Zero Trust | Read | `preflight`, `runtime` (target lookup) |
| Access: Apps and Policies | Read | `preflight`, `runtime` (app and policy lookup) |

For [`10196`](https://developers.cloudflare.com/workers-vpc/reference/troubleshooting/#error-10196-when-deploying-a-worker-with-a-vpc-binding), Cloudflare says the token creator needs the account role and the API token needs the matching permission. An SSO-group-only role may not be inherited. Check **Connectivity Directory Bind** on both. Cloudflare specifically documents **Admin** for direct `tunnel_id` bindings; this uses `cf1:network`. Bind alone returned `10196` in this test. After Admin was added, the response changed to `10021`. The successful run used a token that also had other permissions, so it does not establish the minimum grants for the alpha binding.

## Observed failure

| Attempt | UTC | Result | CF Ray |
|---|---|---|---|
| [GitHub Actions retry](https://github.com/nikolanovoselec/cloudflare-infra-access/actions/runs/47066272183) | 2026-12-03 08:25:07 | HTTP 403 / API error 10196 | `a6412dc8f917f290-IAD` |
| [GitHub Actions, prior public run](https://github.com/nikolanovoselec/cloudflare-infra-access/actions/runs/45603902182) | 2026-11-25 11:23:17 | HTTP 401 / API error 10015 | `a60047ca7ee1b9e3-IAD` |
| GitHub Actions, earlier upload-only run | 2026-11-25 11:03:20 | HTTP 401 / API error 10015 | `a6002a8dbb892d0a-IAD` |
| Standalone Container DO upload | 2026-11-25 10:37:06 | HTTP 401 / API error 10015 | `a6000425fac4323a-ATH` |

The Worker code was unchanged between these REST runs. The earlier `10015` response said: “You do not have access to use Workers VPC Gateway Identity. Please ensure it is enabled. If you are an Enterprise user, reach out to your account team.”

These attempts stopped at upload. Readback verified the Worker was absent before and after the requests. No Container app or endpoint was created, and no runtime traffic was sent.

## Upload shape

The original REST `upload` reproducer uses compatibility date `2026-07-09`, flags `nodejs_compat` and `experimental`, and a dedicated SQLite Container Durable Object. Wrangler and the REST `runtime` probe omit `experimental`. Cloudflare says the [flag cannot be enabled in production](https://developers.cloudflare.com/changelog/post/2026-08-18-connect-handler/); this does not establish whether the alpha TCP interception API works without it. In the Workers API metadata, the alpha binding is a top-level `bindings` entry (equivalent to `unsafe.bindings` in the [pinned Wrangler reference](https://github.com/nouvellonsteph/claudeflare-code/blob/8ea3267a37964cbb4515a849ab92e09a04fa9567/wrangler.jsonc)):

```json
{"name":"GATEWAY_IDENTITY","type":"vpc_network","network_id":"cf1:network","identity":"runtime-email-alpha"}
```

In `upload` mode the HTTP handler has no probe credentials and denies all requests. In `runtime` mode the runner verifies the configured, fixed account resources before uploading and will stop if the target or Access policy no longer matches. The runner generates a five-minute bearer in memory, stores only its digest in the temporary Worker, verifies an unauthenticated request is rejected, then calls the endpoint once. The Container DO passes the bound fetcher to native `interceptOutboundTcp` before startup, leaves direct internet disabled and reads only whether the fixed private service returns an SSH identification line. It does not log in, run commands, accept caller-supplied targets, or fall back to direct TCP.

Upload success proves admission only. Runtime success means registration, TCP connectivity, an SSH greeting, container shutdown and resource cleanup were reported. It does not prove SSH authentication, device posture, or the identity recorded by Gateway. Correlate the run timestamp with Gateway logs to check identity and policy separately.
