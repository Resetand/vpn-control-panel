# Relational configuration model

Design note for a possible future migration. The running service uses the [file revision store](runtime-stack.md). Independent subscription types are implemented by the file store. The proposed SQL tables below preserve those semantics.

## Revisions and identity

One save across the admin panel publishes one configuration revision. In a relational implementation each revision would contain a complete set of configuration rows. Readers would pin the latest committed revision for the duration of a request. Keeping full revisions makes a historical lookup or restore use the same queries as a current read. It also means a one-field edit copies the configuration rows. Measure storage growth and write latency against the number of clients and the frequency of bot registrations before adopting this design.

| Table | Responsibility |
| --- | --- |
| `config_revision` | Revision number, timestamp, actor, description and optional `restored_from`. |
| `node` | A 3x-ui endpoint, credentials or credential reference and node-wide fallback client. |
| `subscription_provider` | Upstream feed URL, refresh interval and entry filter. |
| `inbound` | A stable connection ID, unique tag and label, declared critical/outage flags, and exactly one source. |
| `client` | The existing client ID used by 3x-ui, comment and Telegram identity. |
| `client_subscription_key` | The client's canonical subscription ID and any accepted legacy ID. Both types of public URL can use the same identity. |
| `subscription_type` | Stable type key such as `default` or `abroad`, display name and the full delivery profile, including the announcement, title, support, refresh interval and optional Happ routing. Each type owns its settings. |
| `assignment_list` | One ordered list for a given subscription type, owned by the service or by a particular client. |
| `assignment_item` | A connection's position in a list. |

An entity's ID remains stable across revisions and name changes. Its stored key includes the revision, e.g. `(revision_id, inbound_id)`. References include that same revision, including assignment references to the list and connection. A tag can be renamed or its source replaced while client assignments retain their IDs and positions.

The three connection sources currently need few fields. A row-level constraint can enforce the permitted combinations: a 3x-ui source has a node reference and remote inbound ID with an optional fallback client, a static source has a URI, and a provider source has a provider reference and a selector (exact slug or regex). Provider entries are discovered at runtime. A valid configured selector can temporarily have no matching entry.

## Independent subscription types

`default` is the type initially displayed in the admin UI. There is no parent type. Each configured type has its own explicit service-wide list, which may be empty. For a client, a missing personal list selects that type's service-wide list. A personal list with zero items explicitly delivers zero connections. A missing type is an unknown subscription type.

Within a revision, enforce one global list per type and at most one personal list per client and type. In SQLite, the global uniqueness rule needs a unique index for rows where `client_id IS NULL`. Enforce uniqueness of both connection and position within a list. Provisioning computes the union of managed inbounds needed by a client's types; ordering belongs to each individual subscription.

The legacy file format(../src/vpn_control_plane/data/models.py) fell back from the global Abroad list to the global regular list when the former is absent. When converting an existing configuration, materialize that effective list once for Abroad. Keep explicit empty lists and personal overrides. The legacy delivery code also derived Abroad's title and Happ routing. Capture the existing effective values when moving these fields to type settings. Future edits then affect only their owner. Apply the same conversion when old revisions are read for comparison or restore, keeping the original snapshots intact.

## Save, restore and migration

The panel and bot use one transaction boundary. Compare the draft's base revision with the current revision, merge disjoint changes, validate relationships and publish one complete revision. Conflicting edits return the affected fields. No-op saves and idempotent retries keep the current revision. A full restore publishes a new revision from the selected snapshot. A single-client restore checks historical assignments against the current catalog and preserves unrelated clients.

Node application attempts refer to a committed revision and record their own results. Retrying a failed application does not publish a new revision. Session expiry and revocation, resolved provider entries and monitoring observations have their own lifecycles.

Before any SQL migration, compare the old and new effective assignments, ordering, public URLs and delivery settings for every client and type, including legacy URLs. Preserve the existing public token derivation and migrate stored environment references without persisting their resolved secrets. Inventory references in IDs or tags before assigning relational keys. Preserve existing revision numbers and verify scoped and full restore against the imported history.
