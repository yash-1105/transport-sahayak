#!/usr/bin/env python3
"""End-to-end HTTP smoke test for the self-hosted stack (stdlib only).

Exercises the real deployment through its proxy with SYNTHETIC data only:
auth + CSRF + sessions, citizen profile, Suraksha Mitra registration and its
DPG registry mirror, operator authorisation, pothole / accident reports,
ambiguity reviews, call analytics, OSRM routing, self-hosted reverse geocoding,
the responder registry read path, Signals incident publish → update →
dispatch action, the operator dashboard + export, and WebSocket tickets.

    BASE=http://127.0.0.1:8091 \
    OPERATOR_EMAIL=... OPERATOR_PASSWORD=... python3 scripts/selfhost_smoke.py

The operator account must exist (deploy/ts.sh create-user ...). Every record
created here is tagged "selfhost-smoke" in its id / name / description.
"""
import http.cookiejar
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8091").rstrip("/")
RUN = f"selfhost-smoke-{int(time.time())}"
results = []


class Client:
    def __init__(self, origin=BASE):
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.origin = origin

    def req(self, method, path, body=None, headers=None, origin=True):
        h = {"accept": "application/json"}
        if body is not None:
            h["content-type"] = "application/json"
        if origin and self.origin:
            h["origin"] = self.origin
        h.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
        t0 = time.time()
        try:
            with self.op.open(r, timeout=60) as resp:
                raw = resp.read()
                status = resp.status
                ctype = resp.headers.get("content-type", "")
        except urllib.error.HTTPError as e:
            raw, status, ctype = e.read(), e.code, e.headers.get("content-type", "")
        dt = time.time() - t0
        try:
            payload = json.loads(raw) if "json" in ctype else raw.decode(errors="replace")
        except Exception:
            payload = raw[:200]
        return status, payload, dt


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS" if cond else "FAIL"), "-", name, ("" if cond else f"  [{str(detail)[:300]}]"))


def main():
    anon = Client()
    s, p, _ = anon.req("GET", "/api/health")
    check("web health + DB", s == 200 and p.get("ok") and p.get("db"), p)
    s, p, _ = anon.req("GET", "/exotel/health")
    if BASE.startswith("https://"):
        # The public HTTPS vhost deliberately does not expose the (deferred)
        # Exotel phone line — deploy/host-nginx/transport-sahayak.conf.
        check("exotel NOT publicly exposed via the HTTPS ingress (404)", s == 404, (s, str(p)[:80]))
    else:
        check("exotel health (token auth, self-hosted geocoding)",
              s == 200 and p.get("config", {}).get("stream_auth") == "token"
              and p.get("config", {}).get("self_hosted_geocoding"), p)
    s, p, _ = anon.req("GET", "/", headers={"accept": "text/html"})
    check("frontend renders", s == 200 and "Transport Sahayak" in str(p), s)
    s, p, _ = anon.req("GET", "/map/style.json")
    check("map style served", s == 200 and "pmtiles://{origin}/map/tiles/region.pmtiles" in json.dumps(p), s)
    r = urllib.request.Request(BASE + "/map/tiles/region.pmtiles", headers={"range": "bytes=0-126"})
    with urllib.request.urlopen(r, timeout=10) as resp:
        head = resp.read()
        check("PMTiles range request (206)", resp.status == 206 and head[:7] == b"PMTiles", resp.status)
    s, _, _ = anon.req("GET", "/map/fonts/Noto%20Sans%20Regular/0-255.pbf")
    check("map glyphs served", s == 200, s)
    s, _, _ = anon.req("GET", "/map/maplibre-gl-worker.mjs")
    check("maplibre worker served same-origin", s == 200, s)

    # ── CSRF ────────────────────────────────────────────────────────────────
    s, _, _ = Client(origin="https://evil.example").req("POST", "/api/auth/signin", {"email": "a@b.c", "password": "x"})
    check("CSRF: cross-origin POST rejected (403)", s == 403, s)
    s, _, _ = anon.req("POST", "/api/auth/signin", {"email": "a@b.c", "password": "x"}, origin=False)
    check("CSRF: POST without Origin / Sec-Fetch-Site rejected (403)", s == 403, s)

    # ── Citizen account ─────────────────────────────────────────────────────
    cit = Client()
    email = f"{RUN}@example.invalid"
    pw = secrets.token_urlsafe(14)
    s, p, _ = cit.req("POST", "/api/auth/signup", {"email": email, "password": pw, "fullName": "Smoke Citizen"})
    check("citizen signup → session", s in (200, 201) and p.get("user", {}).get("role") == "citizen", (s, p))
    if BASE.startswith("https://"):
        ck = [c for c in cit.jar if c.name == "ts_session"]
        check("session cookie is Secure + HttpOnly over HTTPS",
              ck and ck[0].secure and ck[0].has_nonstandard_attr("HttpOnly"),
              [(c.name, c.secure, c._rest) for c in cit.jar])
    s, p, _ = cit.req("POST", "/api/auth/signup", {"email": email, "password": pw})
    check("duplicate signup rejected (409)", s == 409, (s, p))
    s, p, _ = cit.req("GET", "/api/auth/session")
    check("session cookie authenticates", p.get("user", {}).get("email") == email, p)
    s, p, _ = cit.req("PUT", "/api/profile", {"blood_group": "O+", "home_city": "Guwahati",
                                              "emergency_contact_1_name": "Synthetic Contact",
                                              "consent_share_medical": True, "role": "operator"})
    check("safety profile save", s == 200, (s, p))
    s, p, _ = cit.req("GET", "/api/profile")
    prof = p.get("profile") if isinstance(p, dict) and "profile" in p else p
    check("safety profile read-back (owner only)", isinstance(prof, dict) and prof.get("blood_group") == "O+", p)
    s, p, _ = cit.req("PUT", "/api/suraksha-mitra", {
        "full_name": "Smoke Volunteer", "phone": "+910000000000", "first_aid_trained": True,
        "base_lat": 26.1445, "base_lng": 91.7362, "location_label": "Synthetic base, Guwahati",
        "coverage_radius_km": 10, "status": "activated"})
    row = p.get("registration") if isinstance(p, dict) and "registration" in p else p
    check("Suraksha Mitra registration (status forced to 'registered')",
          s == 200 and isinstance(row, dict) and row.get("status") == "registered"
          and row.get("coverage_radius_km") == 10, (s, p))
    s, p, _ = cit.req("POST", "/api/signals/publish-volunteer", {})
    check("volunteer mirrored into DPG responder registry", s == 200 and p.get("source") == "signals", (s, p))
    s, p, _ = anon.req("GET", "/api/aggregator/responders")
    mitras = [m for m in p.get("surakshaMitras", []) if "Smoke" in json.dumps(m)]
    check("volunteer served back from the registry", len(mitras) >= 1, len(p.get("surakshaMitras", [])))
    s, p, _ = cit.req("GET", "/api/call-metrics")
    check("citizen denied operator analytics (403)", s == 403, s)
    s, p, _ = cit.req("GET", "/api/signals/dashboard")
    check("citizen denied Network dashboard (403)", s == 403, s)
    s, p, _ = anon.req("POST", "/api/auth/signin", {"email": email, "password": "wrong-password"})
    check("wrong password rejected (401)", s == 401, s)
    s, p, _ = cit.req("POST", "/api/auth/signin", {"email": email, "password": pw, "door": "operator"})
    check("citizen cannot use the operator door (403)", s == 403, s)

    # ── Reports (anonymous, like guests) ────────────────────────────────────
    pid = f"{RUN}-pothole"
    s, p, _ = anon.req("POST", "/api/potholes", {"id": pid, "lat": 26.15, "lng": 91.77, "road": "GS Road (synthetic)",
                                                 "severity": "MEDIUM", "description": RUN})
    check("pothole complaint stored", s == 201, (s, p))
    s, p, _ = anon.req("GET", "/api/potholes")
    check("pothole listed", any(x.get("id") == pid for x in p), len(p) if isinstance(p, list) else p)
    aid = f"{RUN}-acc"
    s, p, _ = anon.req("POST", "/api/accidents", {"id": aid, "lat": 26.1445, "lng": 91.7362,
                                                  "location_label": "Synthetic junction", "description": RUN,
                                                  "severity": "HIGH", "report_mode": "TEXT", "flags": ["Trapped"]})
    check("accident report stored", s == 201, (s, p))

    # ── Routing / geocoding / registry ──────────────────────────────────────
    s, p, dt = anon.req("POST", "/api/routes/matrix", {"origins": [{"lat": 26.1445, "lng": 91.7362},
                                                                    {"lat": 26.1858, "lng": 91.7466}],
                                                        "destination": {"lat": 26.1433, "lng": 91.7898}})
    check(f"OSRM matrix (road-network, trafficAware=false) {dt*1000:.0f} ms",
          s == 200 and "osrm" in json.dumps(p) and "false" in json.dumps(p).lower(), (s, str(p)[:200]))
    s, p, dt = anon.req("POST", "/api/routes/single", {"origin": {"lat": 26.1445, "lng": 91.7362},
                                                       "destination": {"lat": 26.1433, "lng": 91.7898}})
    check(f"OSRM route polyline {dt*1000:.0f} ms", s == 200 and len(json.dumps(p)) > 500, (s, str(p)[:200]))
    s, p, dt = anon.req("GET", "/api/geocode/reverse?lat=26.1445&lng=91.7362")
    check(f"self-hosted reverse geocode {dt*1000:.0f} ms", s == 200 and p.get("label"), (s, p))
    s, p, _ = anon.req("GET", "/api/aggregator/responders?for_matching=1")
    places = p.get("places", {})
    check("responders from DPG registry (curated + synthetic + OSM)",
          p.get("source") == "aggregator" and len(p.get("hospitals", [])) > 0 and len(places.get("hospital") or []) > 0,
          {k: (len(v) if isinstance(v, list) else v) for k, v in p.items()})

    # ── Signals incident → update → dispatch ────────────────────────────────
    incident = {"id": aid, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "reportMode": "TEXT",
                "location": {"lat": 26.1445, "lng": 91.7362}, "locationLabel": "Synthetic junction",
                "vehiclesInvolved": 2, "estimatedCasualties": 1, "description": f"{RUN} two cars collided",
                "flags": ["Trapped"], "severity": "UNKNOWN", "severitySource": None}
    s, p, _ = anon.req("POST", "/api/signals/publish-incident", {"incident": incident})
    item_id = p.get("itemId") if isinstance(p, dict) else None
    check("Signals: incident published (control_room)", p.get("source") == "signals" and item_id, p)
    # Real rule-first assessment (Novita only extracts/classifies; rules decide severity).
    s, assessment, dt = anon.req("POST", "/api/assess", {
        "incident": {"description": "Two cars collided head-on, one person is trapped and bleeding heavily"},
        "signals": {"casualties": 1, "vehiclesInvolved": 2, "entrapment": True, "vulnerableVictim": True},
        "location": {"latlng": [26.1445, 91.7362]}})
    check(f"severity engine assessment {dt*1000:.0f} ms (rule-first; llmUsed={assessment.get('llmUsed') if isinstance(assessment, dict) else '?'})",
          s == 200 and assessment.get("severity") in ("HIGH", "CRITICAL") and assessment.get("agencies"), (s, assessment))
    s, p, dt = anon.req("POST", "/api/guess", {"description": "my car hit a truck on the highway"})
    check(f"incident-type guess {dt*1000:.0f} ms", s == 200 and isinstance(p, dict), (s, p))
    incident["severity"] = assessment.get("severity", "HIGH")
    incident["severitySource"] = "RULE_BASED"
    s, p, _ = anon.req("POST", "/api/signals/update-incident",
                       {"itemId": item_id, "incident": incident, "assessment": assessment})
    check("Signals: severity update (PATCH full state)", p.get("source") == "signals", p)
    s, rp, _ = anon.req("GET", "/api/aggregator/responders?for_matching=1")
    hosp = (rp.get("hospitals") or [{}])[0]
    dispatch = {"id": f"{RUN}-d1", "reportId": aid, "timestamp": incident["timestamp"], "dispatchedTo": "HOSPITAL",
                "entityId": hosp.get("id"), "entityName": hosp.get("name"), "status": "NOTIFIED",
                "routePlanningEstimateKm": 4.2, "messageText": f"{RUN} synthetic notification"}
    s, p, _ = anon.req("POST", "/api/signals/publish-dispatch",
                       {"itemId": item_id, "dispatch": dispatch, "assessedSeverity": "HIGH"})
    check("Signals: dispatch action recorded against registry target", p.get("source") == "signals" and p.get("actionId"), p)

    # ── Operator ────────────────────────────────────────────────────────────
    oe, opw = os.environ.get("OPERATOR_EMAIL"), os.environ.get("OPERATOR_PASSWORD")
    if not (oe and opw):
        check("operator credentials provided for operator tests", False, "set OPERATOR_EMAIL / OPERATOR_PASSWORD")
    else:
        op = Client()
        s, p, _ = op.req("POST", "/api/auth/signin", {"email": oe, "password": opw, "door": "operator"})
        check("operator sign-in via operator door", s == 200 and p.get("user", {}).get("role") in ("operator", "admin"), (s, p))
        s, p, _ = op.req("POST", "/api/call-metrics", {"incident_id": aid, "locale": "hi-IN", "outcome": "submitted",
                                                       "caller_turns": 4, "agent_turns": 5, "total_turns": 9})
        check("call analytics record stored", s in (200, 201), (s, p))
        s, p, _ = op.req("GET", "/api/call-metrics")
        check("operator reads call analytics", s == 200, (s, str(p)[:200]))
        s, p, _ = op.req("POST", "/api/incident-reviews", {"incident_id": aid, "review_status": "kept"})
        check("operator ambiguity review saved", s == 200 and p.get("review_status") == "kept", (s, p))
        s, p, _ = anon.req("GET", "/api/accidents")
        mine = [a for a in p if a.get("id") == aid]
        check("accident list carries review status", mine and mine[0].get("review_status") == "kept", mine)
        s, p, _ = op.req("GET", "/api/signals/dashboard")
        check("operator Network dashboard (Aggregator rollups)", s == 200 and p.get("source") == "signals", (s, str(p)[:300]))
        s, p, _ = op.req("GET", "/api/signals/dashboard/export?format=csv")
        check("operator dashboard export", s == 200 and len(str(p)) > 20, (s, str(p)[:200]))
        s, p, _ = op.req("POST", "/api/auth/signout", {})
        s, p, _ = op.req("GET", "/api/signals/dashboard")
        check("signed-out operator loses access (401)", s == 401, s)

    # ── WS tickets ──────────────────────────────────────────────────────────
    s, p, _ = anon.req("POST", "/api/ws-ticket", {"scope": "chat"})
    check("WS ticket issued", s == 200 and "." in (p.get("ticket") or ""), (s, p))
    s, p, _ = anon.req("POST", "/api/ws-ticket", {"scope": "admin"})
    check("WS ticket: unknown scope rejected", s == 400, (s, p))

    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
