-- Google Maps Platform usage ledger (2026-12 Google Maps restoration).
--
-- One row per (UTC day, API). Counts REQUESTS this server attempted against
-- each paid Google API and, separately, Route Matrix ELEMENTS (origins ×
-- destinations — Google bills the matrix per element, not per HTTP request).
-- Used to enforce the configurable day/month caps in
-- src/lib/server/google/usage.ts and for operator reporting.
--
-- Contains NO user data: no coordinates, no IPs, no queries, no responses.
create table if not exists google_api_usage (
  day       date        not null,
  api       text        not null,
  requests  integer     not null default 0,
  elements  integer     not null default 0,
  errors    integer     not null default 0,
  updated_at timestamptz not null default now(),
  primary key (day, api)
);
