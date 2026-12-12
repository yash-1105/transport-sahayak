// Core domain types for Transport Sahayak

export type SeverityLevel = "CRITICAL" | "SERIOUS" | "MINOR" | "UNKNOWN";

export type DispatchStatus = "NOTIFIED"; // Only status we can confirm — notification sent, nothing more

export interface GeoPoint {
  lat: number;
  lng: number;
}

// ── Map layer types ──────────────────────────────────────────────────────────

export type ServiceLayerType =
  | "HOSPITAL"
  | "AMBULANCE_STATION"
  | "FIRE_STATION"
  | "TOWING_STATION"
  | "MECHANIC"
  | "POLICE"
  | "PHARMACY"
  | "GAS_STATION"
  | "SURAKSHA_MITRA";

// ── Google Places (live, not sample) ─────────────────────────────────────────

export type GooglePlaceType =
  | "hospital"
  | "police"
  | "car_repair"
  | "pharmacy"
  | "gas_station";

// Per Google ToS: only place IDs may be persisted; detail fields are query-time only.
export interface GooglePlace {
  id: string;         // place ID — safe to store per ToS
  name: string;
  lat: number;
  lng: number;
  address: string;
  isOpen: boolean | null; // null = opening-hours data unavailable
  phone: string | null;   // null = no listed number from Google; never fabricated
  placeType: GooglePlaceType;
  distanceToCorridorKm?: number; // perpendicular distance to the Guwahati NH-27 corridor centreline
}

export type AccidentLayerType = "BLACKSPOT" | "POTHOLE" | "REPORTED_ACCIDENT";

export type LayerType = ServiceLayerType | AccidentLayerType;

export interface Hospital {
  id: string;
  sample: true;
  name: string;
  shortName: string;
  lat: number;
  lng: number;
  district: string;
  type: string;
  traumaCapable: boolean;
  traumaLevel: 1 | 2 | 3;
  specialty: string[];
  beds: number;
  phone: string;
  emergency: string;
}

export interface AmbulanceStation {
  id: string;
  sample: true;
  name: string;
  lat: number;
  lng: number;
  district: string;
  contactNumber: string;
  ambulanceCount: number;
  types: ("ALS" | "BLS")[];
  operatingHours: string;
  notes: string;
}

export interface FireStation {
  id: string;
  sample: true;
  name: string;
  lat: number;
  lng: number;
  district: string;
  contactNumber: string;
  vehicleTypes: string[];
  operatingHours: string;
  notes: string;
}

export interface TowingStation {
  id: string;
  sample: true;
  name: string;
  lat: number;
  lng: number;
  district: string;
  contactNumber: string;
  vehicleTypes: string[];
  operatingHours: string;
  notes: string;
}

export interface Mechanic {
  id: string;
  sample: true;
  name: string;
  lat: number;
  lng: number;
  district: string;
  phone: string;
  services: string[];
  operatingHours: string;
}

export interface PoliceStation {
  id: string;
  sample: true;
  name: string;
  lat: number;
  lng: number;
  district: string;
  circle: string;
  phone: string;
  emergency: string;
}

// Community volunteer first-responder ("Suraksha Mitra") — a REAL user
// registration mirrored into the responder registry, NOT sample data. Personal
// contact details (phone) are private/operator-only; the public map exposes
// only non-sensitive coverage info (first name + coverage area + first-aid).
// This is a registration record — nothing here dispatches or activates anyone.
export interface SurakshaMitra {
  id: string;
  sample: false;
  name: string;
  lat: number;
  lng: number;
  locationLabel: string;   // reverse-geocoded base-location label
  coverageRadiusKm: number; // coverage/notification zone radius around the base
  phone: string;           // PRIVATE — never shown to non-operators
  occupation: string;
  firstAidTrained: boolean;
  firstAidLevel: string;
}

export interface Blackspot {
  id: string;
  sample: true;
  name: string;
  lat: number;
  lng: number;
  highway: string;
  district: string;
  accidentsLast3Years: number;
  deathsLast3Years: number;
  primaryHazard: string;
  periodOfPeak: string;
}

export interface Pothole {
  id: string;
  sample: true;
  lat: number;
  lng: number;
  road: string;
  district: string;
  severity: "HIGH" | "MEDIUM" | "LOW";
  diameterCm: number;
  depthCm: number;
  reportedDate: string;
  status: string;
}

// ── Assessment ───────────────────────────────────────────────────────────────

export type AssessmentSeverity = 1 | 2 | 3 | 4; // 1=LOW 2=MEDIUM 3=HIGH 4=CRITICAL
export type ClassifiedBy = "operator" | "rules" | "llm";

export interface AssessmentResult {
  // Classification
  category?: string;
  subType?: string;
  // Severity — always rule-computed, never from LLM
  severity: "LOW" | "MEDIUM" | "HIGH" | "CRITICAL"; // string label from engine
  severityScore: AssessmentSeverity;                  // numeric 1–4
  impactNote: string;                                 // replaces rationale
  appliedModifiers: string[];
  // Dispatch
  agencies: { code: string; label: string }[];
  dataGaps: string[];
  // Provenance
  classifiedBy: ClassifiedBy;
  llmUsed: boolean;
  lowConfidence: boolean;
  jurisdictionState?: string;
}

// ── Hospital candidate (hybrid: curated + Google Places) ─────────────────────

// Unified hospital representation used for ranking and dispatch.
// "curated" entries come from the seed dataset (trauma level + specialties known).
// "unverified" entries come from Google Places (real location, capability unknown).
export interface HospitalCandidate {
  id: string;
  name: string;
  shortName: string;
  lat: number;
  lng: number;
  district: string;
  type: string;
  traumaCapable: boolean;
  traumaLevel: 1 | 2 | 3 | null; // null when capability is unverified
  specialty: string[];
  capabilitySource: "curated" | "unverified";
  placeId?: string; // Google Place ID — only present for Google-sourced entries
}

// ── Matching / routing ────────────────────────────────────────────────────────

export interface RankedHospital {
  hospital: HospitalCandidate;
  rank: 1 | 2 | 3;
  straightLineKm: number;
  roadDistanceKm: number | null;  // from the routing provider — null until fetched
  roadDurationMin: number | null; // Google traffic-aware OR OSRM road-network estimate (see etaSource) — null until fetched
  /** Which provider produced roadDistanceKm/roadDurationMin. */
  etaSource?: RouteEstimateSource;
  /** OSRM (no traffic) figures alongside a Google estimate — the only figures
   *  that may go into persisted dispatch text, Signals, speech or AI prompts. */
  independentDistanceKm?: number | null;
  independentDurationMin?: number | null;
  matchScore: number;
  specialtyMatches: string[];
  routeCoords: [number, number][] | null; // [lat, lng] pairs
  reasoning: string;
}

export interface NearestPolice {
  station: PoliceStation;
  straightLineKm: number;
  roadDistanceKm: number | null;
  roadDurationMin: number | null;
  routeCoords: [number, number][] | null;
  etaSource?: RouteEstimateSource;
  independentDistanceKm?: number | null;
  independentDurationMin?: number | null;
}

export interface NearestFireStation {
  station: FireStation;
  straightLineKm: number;
  roadDistanceKm: number | null;
  roadDurationMin: number | null;
  routeCoords: [number, number][] | null;
}

export interface NearestTowingStation {
  station: TowingStation;
  straightLineKm: number;
  roadDistanceKm: number | null;
  roadDurationMin: number | null;
  routeCoords: [number, number][] | null;
}

export interface NearestAmbulanceStation {
  station: AmbulanceStation;
  straightLineKm: number;
  roadDistanceKm: number | null;
  roadDurationMin: number | null;
  routeCoords: [number, number][] | null;
}

// Honest, non-live ambulance arrival estimate — see AGENTS/CLAUDE hard rule:
// never "live", "tracked", or "en route". "road" = Google Routes drive time;
// "straight_line" = haversine distance / AVG_AMBULANCE_SPEED_KMPH fallback.
export interface AmbulanceEtaEstimate {
  station: AmbulanceStation;
  distanceKm: number;
  source: "road" | "straight_line";
  etaMinutes: number;
}

// ── Event log ────────────────────────────────────────────────────────────────

export interface AccidentReport {
  id: string;
  timestamp: string; // ISO 8601
  reportMode: "SOS" | "TEXT" | "VOICE" | "DISPATCHER" | "CHAT";
  location: GeoPoint;
  /** INDEPENDENT label (self-hosted Nominatim / user landmark / coordinates) —
   *  the only label persisted, published to Signals, put in SMS text or sent to AI. */
  locationLabel: string;
  /** Display-only label (Google address while on the Google map). Never
   *  persisted or sent anywhere — Google Maps content restrictions. */
  locationDisplayLabel?: string;
  vehiclesInvolved: number | null;   // null when unknown (e.g. SOS)
  estimatedCasualties: number | null; // null when unknown
  description: string;
  flags: string[];                    // e.g. ["Trapped", "Heavy bleeding", "SOS"]
  severity: SeverityLevel;            // UNKNOWN until /api/severity is called
  severitySource: "AI" | "RULE_BASED" | null; // null until assessed
}

export interface DispatchRecord {
  id: string;
  reportId: string;
  timestamp: string; // ISO 8601 — when notification was sent
  dispatchedTo: "HOSPITAL" | "AMBULANCE" | "POLICE";
  entityId: string;
  entityName: string;
  status: DispatchStatus; // Always NOTIFIED — we record the send, not the outcome
  routePlanningEstimateKm: number | null; // routing-provider road-network estimate, NOT ETA
  messageText: string; // Exact text of the notification that was sent
}

export interface SeverityAssessedPayload {
  incidentId: string;
  assessment: AssessmentResult;
}

export interface HospitalMatchedPayload {
  incidentId: string;
  rankedHospitals: RankedHospital[];
  nearestPolice: NearestPolice;
}

export interface RouteEstimatedPayload {
  incidentId: string;
  entityId: string;
  entityName: string;
  entityType: "HOSPITAL" | "POLICE" | "FIRE" | "TOWING" | "AMBULANCE";
  roadDistanceKm: number;
  roadDurationMin: number;
  /** Where the estimate came from: Google Routes (traffic-aware), self-hosted
   *  OSRM (road network, no traffic) or a straight-line fallback. */
  source?: RouteEstimateSource;
  /** OSRM road-network estimate computed alongside a Google route — the only
   *  figures the voice/chat briefing may use (Google drive times must not be
   *  converted to speech or given to an AI model). Null when unavailable. */
  independentDistanceKm?: number | null;
  independentDurationMin?: number | null;
  disclaimer: string;
}

export type RouteEstimateSource = "google_traffic" | "osrm" | "straight_line";

export const ETA_DISCLAIMER: Record<RouteEstimateSource, string> = {
  google_traffic:
    "Estimated drive time from the facility, accounting for current traffic, assuming departure now. Source: Google Maps. Not an arrival time — we do not track ambulances.",
  osrm: "Est. drive time from facility, road-network estimate (no live traffic) — vehicle leaving now. We do not track ambulances.",
  straight_line: "Straight-line distance at an assumed average speed — not a road route. We do not track ambulances.",
};

export interface UserReportedPothole {
  id: string;
  lat: number;
  lng: number;
  road: string;
  severity: "HIGH" | "MEDIUM" | "LOW";
  reportedDate: string;
  description?: string;
}

// Row shape for user-reported accidents (PostgreSQL reported_accidents)
export interface DbAccident {
  id: string;
  lat: number;
  lng: number;
  location_label: string;
  description: string | null;
  severity: string | null;
  report_mode: string;
  flags: string[];
  reported_date: string;
  created_at: string;
  // Ambiguity/duplicate review status, joined server-side from incident_reviews
  // (/api/accidents GET). 'ignored' incidents are excluded from the public
  // density heatmap and dimmed in the operator list. Absent = unreviewed.
  review_status?: "open" | "ignored" | "kept" | null;
}

// Row shape returned by /api/potholes (snake_case matches DB column names)
export interface DbPothole {
  id: string;
  lat: number;
  lng: number;
  road: string;
  severity: "HIGH" | "MEDIUM" | "LOW";
  description: string | null;
  reported_date: string;
  status: string;
  created_at: string;
}

export interface DuplicateFlaggedPayload {
  // null when the user chose SKIPPED and no incident was created
  newIncidentId: string | null;
  existingIncidentId: string;
  distanceM: number;
  deltaMinutes: number;
  userAction: "SKIPPED" | "PROCEEDED";
}

export interface EventLogEntry {
  id: string;
  timestamp: string;
  type:
    | "REPORT_CREATED"
    | "SEVERITY_ASSESSED"
    | "HOSPITAL_MATCHED"
    | "ROUTE_ESTIMATED"
    | "DISPATCH_SENT"
    | "DUPLICATE_FLAGGED"
    | "NOTE_ADDED";
  payload:
    | AccidentReport
    | DispatchRecord
    | SeverityAssessedPayload
    | HospitalMatchedPayload
    | RouteEstimatedPayload
    | DuplicateFlaggedPayload
    | { note: string };
}
