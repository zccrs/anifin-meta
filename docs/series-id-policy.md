# Series ID policy

`series_id` identifies the shared anime series across season work records. Every season in one series must use the same value.

- When TMDB has a stable anime series ID, write `tmdb:<series-id>` on every season record. If TMDB has no series-level ID, a verified series-level TVDB ID may be written as `tvdb:<series-id>`. Do not use a season/work ID when it differs from the shared anime series ID, and do not put an internal work ID in this field.
- When no TMDB series ID exists, retain an existing stable shared series ID already used by the season records. Do not invent a new value from an individual work ID. If there is no shared stable ID to reuse, leave the records for manual mapping instead of assigning different per-season IDs.
- Before changing records, confirm that the seasons belong to the same anime series using their metadata and an authoritative cross-season mapping (such as TVDB/Fribb), not title similarity alone.
