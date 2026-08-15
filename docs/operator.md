# Party Wire Operator

The operator, named Mabel by default, is an optional control-plane service for OpenAI Realtime
native SIP. Asterisk sends the call's SIP media directly to OpenAI. Party Wire receives a signed
webhook, accepts and configures the call, attaches a server-side WebSocket for tool calls, and
permits only configured internal transfers.

No RTP audio passes through the Party Wire Python process.

```mermaid
sequenceDiagram
    participant Phone
    participant Asterisk
    participant OpenAI as OpenAI Realtime SIP
    participant PW as Party Wire Operator
    participant Target as Internal target
    Phone->>Asterisk: Dial 0
    Asterisk->>OpenAI: SIP/TLS INVITE + shared-secret header
    OpenAI->>PW: Signed realtime.call.incoming webhook
    PW->>PW: Verify webhook and SIP shared secret
    PW->>OpenAI: Accept call with prompt and tools
    PW->>OpenAI: Attach WebSocket by call_id
    OpenAI->>Phone: Configured operator greeting over SIP/SRTP
    Phone->>OpenAI: "Call Thomas"
    OpenAI->>PW: connect_person("Thomas")
    PW->>PW: Resolve allowlisted extension
    PW->>OpenAI: REFER allowlisted SIP URI
    OpenAI->>Asterisk: SIP REFER
    Asterisk->>Target: Ring through restricted context
    Target->>Phone: PBX bridges normal call
```

## Security model

- OpenAI webhooks are verified from the raw body with the official Python SDK.
- `webhook-id` (or the event ID) is retained in a bounded in-memory deduplication set.
- Asterisk adds `X-PartyWire-Operator-Secret` to its INVITE. Party Wire compares it using a
  timing-safe comparison and rejects a missing or incorrect value with SIP status 403.
- Caller ID is logged only as limited call metadata and is never used for authorization.
- Person and service tools resolve names to configured extensions. The model cannot supply a SIP
  URI, telephone number, URL, command, or arbitrary dialplan target.
- The PJSIP endpoint's `partywire-operator-targets` context must contain only exact internal
  destinations. Do not include a context that can dial the PSTN.
- Conversations and raw audio are not logged.

The SIP shared header is a strong origin check only if OpenAI preserves the custom INVITE header.
The current `realtime.call.incoming` schema includes SIP INVITE headers, but this exact header must
still be confirmed in the first live test. If it is absent, calls will be rejected rather than
falling back to caller-ID authorization.

## 1. Party Wire configuration

Add the household's existing extensions to the untracked
`/opt/partywire/config/services.yaml`. The repository does not contain a family extension map, so
these values must come from the deployed PBX:

```yaml
services:
  weather:
    enabled: true
    extension: 610
    # existing weather settings remain here
  jokes:
    enabled: true
    extension: 611
  stories:
    enabled: true
    extension: 612
  podcasts:
    enabled: true
    extension: 613

  operator:
    enabled: false  # the environment flag below is authoritative in deployment
    name: Mabel  # 1-40 letters/numbers plus spaces, periods, apostrophes, or hyphens
    bind_host: 127.0.0.1
    bind_port: 8080
    webhook_path: /api/openai/realtime/webhook
    refer_uri_template: "sip:{extension}@YOUR_ASTERISK_SIP_DOMAIN"
    max_call_seconds: 900
    directory:
      - name: Thomas
        aliases: [Tom]
        extension: EXISTING_THOMAS_EXTENSION
      - name: Eleanor
        aliases: []
        extension: EXISTING_ELEANOR_EXTENSION
      - name: Cara
        aliases: []
        extension: EXISTING_CARA_EXTENSION
      - name: Matt
        aliases: []
        extension: EXISTING_MATT_EXTENSION
      - name: Grandma
        aliases: []
        extension: EXISTING_GRANDMA_EXTENSION
```

Replace every uppercase placeholder. Extensions must be 1-12 digits or telephone dial symbols.
The REFER template must produce a restricted `sip:` or `sips:` URI and may contain only the one
`{extension}` substitution.

Create a 32-byte or longer SIP secret and an environment file. Use the same generated value for
`PARTYWIRE_OPERATOR_SIP_SECRET` here and in Asterisk; do not print it afterward:

```bash
sudo install -d -o root -g partywire -m 0750 /etc/partywire
sudo install -o root -g partywire -m 0640 /opt/partywire/.env.example \
  /etc/partywire/operator.env
sudo vi /etc/partywire/operator.env
```

Populate:

```dotenv
OPENAI_API_KEY=YOUR_PROJECT_API_KEY
OPENAI_PROJECT_ID=proj_YOUR_PROJECT_ID
OPENAI_WEBHOOK_SECRET=YOUR_WEBHOOK_SIGNING_SECRET
OPENAI_REALTIME_MODEL=gpt-realtime-2.1-mini
OPENAI_REALTIME_VOICE=
PARTYWIRE_OPERATOR_ENABLED=true
PARTYWIRE_OPERATOR_SIP_SECRET=THE_SHARED_RANDOM_VALUE
```

Leaving `OPENAI_REALTIME_VOICE` blank uses the model default. To experiment, set it to a voice
currently listed by the OpenAI Realtime documentation; do not assume an old voice name remains
supported.

## 2. OpenAI project and webhook

In the OpenAI API dashboard:

1. Select the project whose ID is in `OPENAI_PROJECT_ID`.
2. Open **Project > Webhooks** and create an endpoint.
3. Use the final public HTTPS URL, for example
   `https://operator.example.net/api/openai/realtime/webhook`.
4. Subscribe to `realtime.call.incoming`.
5. Copy the one-time signing secret into `OPENAI_WEBHOOK_SECRET`.

The URL must be externally reachable with a publicly trusted TLS certificate. Party Wire listens
on loopback by default; use an existing reverse proxy to publish only the webhook path to
`http://127.0.0.1:8080`. Do not expose the entire Party Wire directory or install a tunnel as part
of this feature. OpenAI does not follow webhook redirects, so configure the final URL directly.

For an existing Nginx HTTPS virtual host, the narrow route is:

```nginx
location = /api/openai/realtime/webhook {
    limit_except POST { deny all; }
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $host;
    proxy_set_header Webhook-Id $http_webhook_id;
    proxy_set_header Webhook-Timestamp $http_webhook_timestamp;
    proxy_set_header Webhook-Signature $http_webhook_signature;
    proxy_pass_request_body on;
}
```

Validate and reload the already-installed proxy with its normal operational procedure. Do not put
the signing secret in Nginx; Party Wire verifies the forwarded signature.

## 3. Asterisk PJSIP and dialplan

Party Wire intentionally does not own `/etc/asterisk/pjsip.conf`. Adapt and include
`/opt/partywire/asterisk/pjsip_openai.conf.example`. Reuse a working TLS transport when possible;
otherwise create the commented `transport-tls` example with the system CA bundle and
`verify_server=yes`.

```ini
; /etc/asterisk/pjsip.conf
#include pjsip_partywire_openai.conf
```

```bash
sudo install -o root -g asterisk -m 0640 \
  /opt/partywire/asterisk/pjsip_openai.conf.example \
  /etc/asterisk/pjsip_partywire_openai.conf
sudo vi /etc/asterisk/pjsip_partywire_openai.conf
```

If the Asterisk group has a different name, substitute it. The endpoint requires no SIP
registration and sends `PJSIP/PROJECT_ID@partywire-openai` to
`sip.api.openai.com:5061` over TLS with SDES-SRTP.

Install the Party Wire dialplan include as usual. Put identifiers and the shared secret in a
separate untracked include:

```ini
; /etc/asterisk/partywire_operator_secrets.conf
[globals]
PARTYWIRE_OPENAI_PROJECT_ID=proj_YOUR_PROJECT_ID
PARTYWIRE_OPERATOR_SIP_SECRET=THE_SAME_SHARED_RANDOM_VALUE
```

```bash
sudo install -o root -g asterisk -m 0640 /dev/null \
  /etc/asterisk/partywire_operator_secrets.conf
sudo vi /etc/asterisk/partywire_operator_secrets.conf
```

Add both includes outside all contexts in `/etc/asterisk/extensions.conf`:

```ini
#include partywire_operator_secrets.conf
#include extensions_partywire.conf
```

Inside the phones' existing context:

```ini
include => partywire-services
```

The checked-in `[partywire-operator-targets]` context allows 610-613. Add one exact line for each
configured person, mapping to the context that already rings that extension:

```ini
exten => EXISTING_THOMAS_EXTENSION,1,Goto(YOUR_INTERNAL_CONTEXT,${EXTEN},1)
exten => EXISTING_ELEANOR_EXTENSION,1,Goto(YOUR_INTERNAL_CONTEXT,${EXTEN},1)
```

Repeat for Cara, Matt, and Grandma. Do not use a catch-all pattern and do not include an outbound
trunk context.

The INVITE header is applied in a PJSIP pre-dial handler so it is attached to the outbound OpenAI
channel rather than the caller channel. If the OpenAI call cannot be answered, extension 0 plays
the pre-generated local `partywire/operator-unavailable` announcement and hangs up cleanly.

## 4. Network requirements

Allow outbound TCP/TLS 5061 to the DNS addresses returned for `sip.api.openai.com`. SIP negotiates
SRTP separately. As documented by OpenAI on 2026-08-15, bidirectional UDP SRTP may use:

- `13.79.45.80/28`
- `23.98.140.64/28`
- `40.67.149.176/28`
- `40.83.204.240/28`

Recheck the [official Realtime SIP guide](https://developers.openai.com/api/docs/guides/realtime-sip)
before changing firewall rules; external ranges can change. Limit rules to the documented
destinations and required UDP flows rather than weakening the host firewall globally. NAT must
preserve Asterisk's advertised signaling and RTP addresses.

## 5. Install, start, and verify

```bash
cd /opt/partywire
sudo git pull --ff-only
sudo ./scripts/install.sh
sudo systemctl restart partywire-operator.service
sudo systemctl status partywire-operator.service --no-pager
sudo journalctl -u partywire-operator.service -n 100 --no-pager
sudo tail -n 100 /opt/partywire/logs/partywire.log
```

Reload and inspect Asterisk without restarting existing calls:

```bash
sudo asterisk -rx "pjsip reload"
sudo asterisk -rx "dialplan reload"
sudo asterisk -rx "pjsip show endpoint partywire-openai"
sudo asterisk -rx "pjsip show aor partywire-openai"
sudo asterisk -rx "dialplan show 0@partywire-services"
sudo asterisk -rx "dialplan show partywire-operator-targets"
```

`pjsip show endpoint` confirms parsed configuration; it does not prove that TLS, SRTP, webhook
delivery, or REFER works. No registration status is expected.

## 6. Live acceptance tests

Person transfer:

1. Pick up an internal Party Wire telephone and dial 0.
2. Confirm the operator uses the configured name: “Party Wire, this is Mabel. How may I connect your call?”
3. Say “Call Thomas.”
4. Confirm the operator gives a brief acknowledgement and Thomas's physical phone rings.
5. Answer Thomas's phone and confirm the two physical phones are bridged normally.
6. Confirm the OpenAI call/session ends after REFER and no Realtime usage remains in the
   person-to-person conversation.

Service tests:

1. Dial 0 and ask “What's the weather?” Confirm the operator uses the existing local Weather cache; no
   second weather client or live Open-Meteo request is made during the call.
2. Dial 0 and say “Tell me a joke.” Confirm the call transfers to extension 611 and the existing
   local Dial-a-Joke behavior is unchanged.
3. Repeat with a story and kids podcast, confirming extensions 612 and 613.

Watch both logs during the first test:

```bash
sudo journalctl -fu partywire-operator.service
sudo asterisk -rvvv
```

## Tools and extension points

The operator receives only these tools:

- `list_directory` and `list_services`: read-only allowlist discovery.
- `get_weather`: read-only formatting of the existing local Party Wire weather cache.
- `connect_person` and `connect_service`: side-effecting REFER to a configured extension.
- `hangup`: side-effecting termination of the active `call_id`.

New tools should be small `OperatorTool` registrations with a JSON object schema and a narrow
executor. Read-only and side-effecting behavior must remain explicit. Never expose general HTTP,
shell, filesystem, Asterisk CLI, or arbitrary dialing capabilities.

## Troubleshooting and limitations

- **Webhook 400:** confirm the reverse proxy forwards the raw request body and the three
  `webhook-*` headers unchanged. Confirm the signing secret belongs to the selected project.
- **Webhook never arrives:** confirm the exact public HTTPS URL, subscription to
  `realtime.call.incoming`, certificate trust, reverse-proxy path, and firewall.
- **Call rejected with 403:** inspect whether `X-PartyWire-Operator-Secret` appears in the verified
  webhook's SIP header list using temporary metadata-only debugging. Never log its value. Confirm
  the two secret files match.
- **TLS failure:** check system time, CA bundle, DNS, `verify_server=yes`, SNI/domain, and outbound
  TCP 5061. Do not disable certificate verification as a permanent fix.
- **One-way or no audio:** inspect Asterisk external signaling/media addresses, NAT port mapping,
  SDES-SRTP negotiation, codec selection, and the current OpenAI media ranges.
- **REFER returns 200 but no phone rings:** OpenAI's 200 means REFER was handed to the SIP peer,
  not that Asterisk completed the transfer. Inspect Asterisk SIP logging, the Refer-To host, the
  endpoint context, and the exact allowlist line.
- **Fallback plays:** inspect `${DIALSTATUS}`, operator service health, webhook delivery, and OpenAI
  call-control errors.

The automated suite mocks OpenAI and does not spend API credits. This implementation has not been
validated against the household's OpenAI project, public webhook, NAT, TLS/SRTP path, or Asterisk
REFER behavior; those remain deployment-specific live acceptance steps.
