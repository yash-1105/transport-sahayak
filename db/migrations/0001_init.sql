-- Transport Sahayak — self-hosted PostgreSQL schema (replaces Supabase, 2026-12).
--
-- Translated from supabase/migrations/*.sql (kept in the repo for history) plus
-- the two report tables that existed only in the hosted Supabase project
-- (potholes, reported_accidents — columns taken from the generated
-- src/lib/database.types.ts). Supabase's auth.users is replaced by app_users;
-- Supabase row-level security (auth.uid()) is replaced by ownership checks in
-- the Next.js API routes (src/lib/server/*), which are the ONLY database
-- client — the browser never talks to PostgreSQL.
--
-- Applied by scripts/db-migrate.mjs (idempotent, tracked in schema_migrations).

create extension if not exists pgcrypto;
create extension if not exists citext;

-- ── Accounts (replaces auth.users) ────────────────────────────────────────────
-- role is NEVER settable through the public API: signup always creates
-- 'citizen'; 'operator' / 'admin' are granted only by scripts/create-user.mjs
-- run by a server administrator (admin ⊇ operator).
create table app_users (
  id uuid primary key default gen_random_uuid(),
  email citext not null unique,
  password_hash text not null,          -- scrypt$N$r$p$salt_b64$hash_b64
  full_name text,
  role text not null default 'citizen' check (role in ('citizen', 'operator', 'admin')),
  disabled boolean not null default false,
  failed_logins integer not null default 0,
  locked_until timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  last_login_at timestamptz
);

-- Server-side sessions. Only the SHA-256 of the cookie token is stored, so a
-- database read never yields a usable session token.
create table app_sessions (
  token_hash text primary key,
  user_id uuid not null references app_users(id) on delete cascade,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  last_seen_at timestamptz not null default now(),
  user_agent text,
  ip text
);
create index app_sessions_user_idx on app_sessions(user_id);
create index app_sessions_expiry_idx on app_sessions(expires_at);

-- ── Citizen safety profile (1:1 with app_users) ───────────────────────────────
create table profiles (
  id uuid primary key references app_users(id) on delete cascade,
  full_name text,
  phone text,
  blood_group text,
  date_of_birth date,
  home_city text,
  allergies text,
  medical_conditions text,
  medications text,
  emergency_contact_1_name text,
  emergency_contact_1_phone text,
  emergency_contact_1_relation text,
  emergency_contact_2_name text,
  emergency_contact_2_phone text,
  emergency_contact_2_relation text,
  vehicle_registration text,
  consent_share_medical boolean default false,
  created_at timestamptz default now(),
  updated_at timestamptz default now()
);

-- ── Suraksha Mitra volunteer registration (1:1) ───────────────────────────────
create table suraksha_mitra (
  user_id uuid primary key references app_users(id) on delete cascade,
  full_name text not null,
  phone text not null,
  email text,
  occupation text,
  first_aid_trained boolean default false,
  first_aid_level text,
  highway text,
  patrol_stretch text,
  district text,
  city text,
  base_lat double precision,
  base_lng double precision,
  availability text,
  vehicle_available boolean default false,
  blood_group text,
  languages text,
  good_samaritan_consent boolean default false,
  status text default 'registered',
  created_at timestamptz default now(),
  location_label text,            -- 20260803120000_suraksha_mitra_location_label
  coverage_radius_km integer      -- 20260804120000_suraksha_mitra_coverage_radius
);

-- ── Post-call analytics (operator-only read; transcripts included) ────────────
create table voice_call_metrics (
  id uuid primary key default gen_random_uuid(),
  incident_id text,
  locale text,
  outcome text,
  started_at timestamptz,
  ready_at timestamptz,
  dispatched_at timestamptz,
  ended_at timestamptz,
  time_to_dispatch_ms integer,
  call_duration_ms integer,
  caller_turns integer,
  agent_turns integer,
  total_turns integer,
  questions_asked integer,
  productive_turns integer,
  fields_collected jsonb,
  reconnects integer default 0,
  transcript jsonb,
  created_at timestamptz default now()
);
create index voice_call_metrics_incident_idx on voice_call_metrics(incident_id);
create index voice_call_metrics_created_idx on voice_call_metrics(created_at desc);

-- ── Incident ambiguity reviews (operator-only) ────────────────────────────────
create table incident_reviews (
  incident_id text primary key,
  review_status text default 'open',
  duplicate_of text,
  reviewed_at timestamptz,
  created_at timestamptz default now()
);

-- ── Citizen reports (anonymous/guest reporting stays allowed) ─────────────────
create table potholes (
  id text primary key,
  lat double precision not null,
  lng double precision not null,
  road text not null,
  severity text not null,
  description text,
  status text not null default 'reported',
  reported_date date not null default current_date,
  created_at timestamptz not null default now()
);
create index potholes_created_idx on potholes(created_at desc);

create table reported_accidents (
  id text primary key,
  lat double precision not null,
  lng double precision not null,
  location_label text not null,
  description text,
  severity text,
  report_mode text not null,
  flags text[] not null default '{}',
  reported_date date not null default current_date,
  created_at timestamptz not null default now()
);
create index reported_accidents_created_idx on reported_accidents(created_at desc);
