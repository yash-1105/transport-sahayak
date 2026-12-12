"use client";
import { create } from "zustand";

// Auth state. Mirrors the localeStore Zustand pattern: a plain store, hydrated
// once at module load. Self-hosted (2026-12): authentication is BACKEND-MANAGED
// — /api/auth/* (scrypt-hashed passwords in PostgreSQL, HttpOnly session
// cookie, server-side sessions); this store only mirrors the result. Like the
// former prototype setup (email confirmation disabled), signUp returns a live
// session immediately.
//
// The app is fronted by a full-screen AuthGate (src/components/auth/AuthGate):
// a user must sign in, OR continue as a GUEST, before the app mounts. Guest is
// a client-only bypass (persisted in sessionStorage so a mid-emergency refresh
// doesn't re-gate) and is cleared the moment a real session appears or on
// sign-out. needsOnboarding drives the one-time post-SIGNUP flow (profile →
// Suraksha Mitra), never a returning sign-in.

export interface SignUpMeta {
  fullName?: string;
}

interface AuthResult {
  error: string | null;
  // True when the project still has email confirmation ON (signUp returned no
  // session). The prototype expects this to be OFF; surfaced so the UI can tell
  // the user to confirm rather than silently appearing to do nothing.
  needsEmailConfirm?: boolean;
}

// The signed-in user as returned by /api/auth/* — the same id / email /
// user_metadata.full_name fields the UI used before, plus the SERVER-derived
// role (never settable from the client).
export type UserRole = "citizen" | "operator" | "admin";
export interface User {
  id: string;
  email: string;
  role: UserRole;
  user_metadata: { full_name?: string };
}

interface AuthState {
  user: User | null;
  loading: boolean; // initial session hydration in flight
  ready: boolean; // hydration finished at least once
  configured: boolean; // account service available on this deployment
  isGuest: boolean; // client-only emergency bypass of the gate
  needsOnboarding: boolean; // post-signup guided flow is active
  gateInitialTab: "signup" | "signin"; // which tab the full-screen gate opens on
  // ── PWA launch home (standalone only) ──────────────────────────────────────
  // launchIntent = the action tapped on the standalone home screen (PWAHome),
  // consumed once by MapView on mount then cleared. pwaEntered flips true the
  // moment the user leaves the home screen so the gate stops re-showing it;
  // it's in-memory only, so a fresh cold launch of the PWA resets to the home.
  // "report" opens the full report sheet (manual/describe form); "voice" starts
  // the SOS voice dispatcher — mirrors the map's two report FABs.
  launchIntent: "voice" | "report" | "dashboard" | "profile" | null;
  // Voice-bot language chosen on the PWA home before entering (voice launch only).
  // Includes "as-IN" (Assamese) — reachable via the in-call language selector.
  launchVoiceLocale: "en-IN" | "hi-IN" | "as-IN" | null;
  pwaEntered: boolean;
  signUp: (email: string, password: string, meta?: SignUpMeta) => Promise<AuthResult>;
  signIn: (email: string, password: string, door?: "operator" | "admin") => Promise<AuthResult>;
  signOut: () => Promise<void>;
  continueAsGuest: () => void;
  exitGuest: (tab?: "signup" | "signin") => void;
  beginOnboarding: () => void;
  finishOnboarding: () => void;
  setLaunchIntent: (intent: "voice" | "report" | "dashboard" | "profile", voiceLocale?: "en-IN" | "hi-IN" | "as-IN") => void;
  clearLaunchIntent: () => void;
  enterPwa: () => void;
}

const GUEST_KEY = "ts_guest";

function getInitialGuest(): boolean {
  if (typeof window === "undefined") return false;
  return sessionStorage.getItem(GUEST_KEY) === "1";
}

// ── Roles ─────────────────────────────────────────────────────────────────────
// Operator / administrator status is a SERVER-SIDE role on the account
// (app_users.role), granted only by scripts/create-user.mjs run by a server
// administrator — never by signing up, never settable from the browser, and
// every operator-only API re-checks it server-side. An Administrator is a
// SUPER-role: admin ⇒ also an operator plus the admin-only oversight.
export function isAdminUser(user?: Pick<User, "role"> | null): boolean {
  return user?.role === "admin";
}
export function isOperatorUser(user?: Pick<User, "role"> | null): boolean {
  return user?.role === "operator" || user?.role === "admin";
}

async function postAuth(path: string, body: unknown): Promise<{ ok: boolean; status: number; data: Record<string, unknown> }> {
  try {
    const res = await fetch(path, {
      method: "POST",
      headers: { "content-type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify(body ?? {}),
    });
    const data = (await res.json().catch(() => ({}))) as Record<string, unknown>;
    return { ok: res.ok, status: res.status, data };
  } catch {
    return { ok: false, status: 0, data: { error: "Network error — please check your connection and try again." } };
  }
}

export const useAuthStore = create<AuthState>((set) => ({
  user: null,
  loading: true,
  ready: false,
  configured: true,
  isGuest: getInitialGuest(),
  needsOnboarding: false,
  gateInitialTab: "signup",
  launchIntent: null,
  launchVoiceLocale: null,
  pwaEntered: false,

  async signUp(email, password, meta) {
    const r = await postAuth("/api/auth/signup", { email: email.trim(), password, fullName: meta?.fullName });
    if (!r.ok) return { error: String(r.data.error ?? "Could not create the account — please try again.") };
    // The server seeds the profiles shell row and sets the session cookie.
    applyUser(r.data.user as User);
    return { error: null };
  },

  async signIn(email, password, door) {
    const r = await postAuth("/api/auth/signin", { email: email.trim(), password, door });
    if (!r.ok) return { error: String(r.data.error ?? "Incorrect email or password.") };
    applyUser(r.data.user as User);
    return { error: null };
  },

  async signOut() {
    // Clear the guest bypass and any in-flight onboarding first, so signing out
    // always returns to the gate (never leaves a stale guest/onboarding state).
    if (typeof window !== "undefined") sessionStorage.removeItem(GUEST_KEY);
    // Also drop the PWA launch state so signing out returns to the home screen
    // (in a browser these are inert — pwaEntered is only ever set in standalone).
    set({ isGuest: false, needsOnboarding: false, pwaEntered: false, launchIntent: null, launchVoiceLocale: null });
    await postAuth("/api/auth/signout", {});
    useAuthStore.setState({ user: null });
  },

  continueAsGuest() {
    if (typeof window !== "undefined") sessionStorage.setItem(GUEST_KEY, "1");
    set({ isGuest: true });
  },

  // Leave guest mode WITHOUT signing out (there is no session) — returns the
  // guest to the full-screen gate so they can create/sign in to an account.
  // `tab` selects which tab the gate opens on (the header "Sign in" pill passes
  // "signin"). Used instead of a header modal so a guest sees the same
  // redesigned auth screen as a fresh visitor.
  exitGuest(tab = "signup") {
    if (typeof window !== "undefined") sessionStorage.removeItem(GUEST_KEY);
    set({ isGuest: false, gateInitialTab: tab });
  },

  beginOnboarding() {
    set({ needsOnboarding: true });
  },

  finishOnboarding() {
    set({ needsOnboarding: false });
  },

  // PWA launch home → app. setLaunchIntent records the tapped action; enterPwa
  // dismisses the home screen so the app (children) mounts; MapView reads the
  // intent on mount and calls clearLaunchIntent once consumed.
  setLaunchIntent(intent, voiceLocale) {
    set({ launchIntent: intent, launchVoiceLocale: voiceLocale ?? null });
  },
  clearLaunchIntent() {
    set({ launchIntent: null, launchVoiceLocale: null });
  },
  enterPwa() {
    set({ pwaEntered: true });
  },
}));

// ── Hydrate once at module load (browser only) ────────────────────────────────
// /api/auth/session restores the cookie-backed session. A real session always
// supersedes guest mode (clear the flag + its sessionStorage key).
function applyUser(user: User | null) {
  if (user && typeof window !== "undefined") sessionStorage.removeItem(GUEST_KEY);
  useAuthStore.setState({
    user,
    loading: false,
    ready: true,
    ...(user ? { isGuest: false } : null),
  });
}

if (typeof window !== "undefined") {
  fetch("/api/auth/session", { credentials: "same-origin", cache: "no-store" })
    .then((r) => r.json())
    .then((d: { configured?: boolean; user?: User | null }) => {
      if (d.configured === false) useAuthStore.setState({ configured: false });
      applyUser(d.user ?? null);
    })
    .catch(() => applyUser(null));
} else {
  useAuthStore.setState({ loading: false, ready: true });
}

// Derived operator flag — true for a signed-in user whose SERVER-assigned role
// is operator or admin (admin ⊇ operator). Never settable; no signup path can
// produce it. UI visibility only — operator APIs enforce the role server-side.
export function useIsOperator(): boolean {
  return useAuthStore((s) => isOperatorUser(s.user));
}

// Derived administrator (super-role) flag — admin-only oversight on top of the
// operator surfaces. Same derivation guarantees as useIsOperator.
export function useIsAdmin(): boolean {
  return useAuthStore((s) => isAdminUser(s.user));
}
