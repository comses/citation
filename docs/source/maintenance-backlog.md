# Maintenance backlog

Catalog serves a read-only archive of reviewed publications. Readers can search, open publication records, and explore visualizations. The December 2026 audit found no release blocker for those pages among the items below. If maintenance capacity returns, pick the section that matches the next planned use of Citation or Catalog. The C-numbers refer to the original audit findings.

## Before the next Zotero import

- **C09 — Make article imports safe to retry.** The importer saves an article before its creators and tags, then skips that Zotero key on retry. A code tag also writes to a transient attribute. Save the article and its related rows in one transaction and persist code links as `CodeArchiveUrl` records. Test a failure after the article is saved, then retry and verify that all expected rows exist exactly once. Check earlier imports for partial records before using them in a new archive snapshot.

## When research exports are needed

- **C14 — Export empty relations with their headers.** The multi-file research export infers DataFrame columns from rows. With no authors or archive URLs, later column lookups can fail. Define the expected columns for empty inputs. Verify all eleven files for a reviewed publication with no optional relations and for a catalog with no reviewed publications.
- **C15 — Bound memory during CSV streaming.** The single-file exporter iterates a queryset that caches every publication, including its abstract. Use a chunked iterator that supports the exporter’s related-object prefetches. Test across a batch boundary and verify that streamed and file output still agree.

## Before a metadata cleanup using suggested merges

- **C12 — Preserve container provenance.** Moving publications alone leaves protected raw records and aliases pointing to discarded containers. Reuse the existing container merger’s relationship handling. Test that both the raw record and alias survive on the intended container.
- **C13 — Handle overlapping three-way merges.** The relationship movers remember which links the survivor had at the start. If two discarded records share a link, both can try to move it and violate uniqueness. Track links as they move. Test the case where only the two discarded records share a publication and verify one surviving link and the corresponding audit history.

## If live curation or author outreach resumes

- **C07 — Restore publication creation.** The serializer removes required nested inputs twice and the endpoint does not supply the required creator and container to the model. Use a single extraction step, take the creator from the authenticated request, and validate the container. Test a successful POST including its nested rows and audit command.
- **C11 — Verify archive URL reclassification.** The concurrency fix changed how audited updates capture foreign keys. First test a curator changing only the category of an existing URL. Check the saved category, old and new IDs, and both audit labels. Use that result to decide whether any implementation change remains.
- **C08 — Connect the Django admin to audited writes.** Citation registers the default publication admin even though it defines an audited assignment action. If staff will edit through admin, exercise the registered admin in a request test and verify attribution and search notification. If staff will edit only through the curator workflow, a read-only publication admin is simpler.
- **C10 — Verify recipients before sending correspondence.** The archive-status filters can select authors in the wrong group, and an empty eligible-author list can broaden the selection. Match the status used in the correspondence preview. Test exact recipient IDs for each status and zero recipients when the eligible pool is exhausted.
