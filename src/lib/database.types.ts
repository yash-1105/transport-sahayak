// Row types for the self-hosted PostgreSQL schema (db/migrations/*.sql).
// Hand-maintained (replaces the former Supabase-CLI-generated file) — keep in
// step with the migrations. Dates/timestamps arrive as ISO strings over JSON.

export interface ProfileRow {
  id: string;
  full_name: string | null;
  phone: string | null;
  blood_group: string | null;
  date_of_birth: string | null;
  home_city: string | null;
  allergies: string | null;
  medical_conditions: string | null;
  medications: string | null;
  emergency_contact_1_name: string | null;
  emergency_contact_1_phone: string | null;
  emergency_contact_1_relation: string | null;
  emergency_contact_2_name: string | null;
  emergency_contact_2_phone: string | null;
  emergency_contact_2_relation: string | null;
  vehicle_registration: string | null;
  consent_share_medical: boolean | null;
  created_at: string | null;
  updated_at: string | null;
}
export type ProfileInsert = Partial<ProfileRow> & { id: string };

export interface SurakshaMitraRow {
  user_id: string;
  full_name: string;
  phone: string;
  email: string | null;
  occupation: string | null;
  first_aid_trained: boolean | null;
  first_aid_level: string | null;
  highway: string | null;
  patrol_stretch: string | null;
  district: string | null;
  city: string | null;
  base_lat: number | null;
  base_lng: number | null;
  availability: string | null;
  vehicle_available: boolean | null;
  blood_group: string | null;
  languages: string | null;
  good_samaritan_consent: boolean | null;
  status: string | null;
  created_at: string | null;
  location_label: string | null;
  coverage_radius_km: number | null;
}
export type SurakshaMitraInsert = Partial<SurakshaMitraRow> & { user_id: string; full_name: string; phone: string };

export interface VoiceCallMetricsRow {
  id: string;
  incident_id: string | null;
  locale: string | null;
  outcome: string | null;
  started_at: string | null;
  ready_at: string | null;
  dispatched_at: string | null;
  ended_at: string | null;
  time_to_dispatch_ms: number | null;
  call_duration_ms: number | null;
  caller_turns: number | null;
  agent_turns: number | null;
  total_turns: number | null;
  questions_asked: number | null;
  productive_turns: number | null;
  fields_collected: unknown;
  reconnects: number | null;
  transcript: unknown;
  created_at: string | null;
}

export interface IncidentReviewRow {
  incident_id: string;
  review_status: string | null;
  duplicate_of: string | null;
  reviewed_at: string | null;
  created_at: string | null;
}
