# Feishu cloud document access

Issue: #1844. The first implementation reads explicitly shared docx links; wiki and live verification remain open.

## User path

The owner supplies a Feishu or Lark document link and asks PPMA to read it. The connector resolves
only supported document links for its configured region and reads a bounded document through the
provider API. PPMA receives the document text with its source identity. Revision is not yet returned. An inaccessible document, an unsupported link, or a truncated result is stated clearly;
no failure is presented as an empty document.

## Identity and scope

The existing connector authenticates as a tenant application, not the owner. An application token
must not be described as giving access to all documents visible in the owner's client. The document
must be shared with the application and the provider must grant the necessary document scopes.
User-identity OAuth is a separate design and is not implied by this proposal. Do not expand access
to an entire drive or automatically ingest documents merely because they are discoverable.

## Implementation questions to settle

- Verify the provider's current document APIs, supported token types, sharing model, permissions,
  and distinction between document and wiki links against the official documentation.
- Establish how an owner-supplied URL reaches a connector resource or read tool through the actual
  PPMA request path, including flow clearance and sensitivity, before claiming end-to-end support.
- Validate the hostname and document token without fetching arbitrary URLs; the configured region
  determines the API endpoint. Reject unsupported formats and cross-region links.
- Limit response bytes, page count, total text and execution time; surface truncation explicitly.
  Preserve document identity and revision in provenance. Never log tokens or document contents.
- Cover access denial, malformed links, pagination, oversized documents, provider errors and
  successful reads with fake provider tests. Add an end-to-end fake test that demonstrates an
  owner request reaching the connector and producing a grounded answer.
- Document the exact setup and limitations, including application sharing and authorization.

## Acceptance

A supported document explicitly shared with the application can be read by request; inaccessible
or unsupported documents fail clearly. Offline tests demonstrate the complete path without a real
provider call. The initial connector tool is implemented; full PPMA request-path and live tenant verification remain open.
