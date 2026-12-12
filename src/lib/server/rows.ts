// Whitelisted column coercion for the owner-scoped upserts (profiles,
// suraksha_mitra). Unknown keys are dropped; ownership columns (id / user_id)
// are NEVER taken from the request body — always from the session.
export type ColKind = "text" | "bool" | "date" | "float" | "int";

export function coerceColumns(
  body: Record<string, unknown>,
  spec: Record<string, ColKind>,
): Record<string, string | number | boolean | null> {
  const out: Record<string, string | number | boolean | null> = {};
  for (const [col, kind] of Object.entries(spec)) {
    if (!(col in body)) continue;
    const v = body[col];
    if (v === null || v === undefined || v === "") {
      out[col] = kind === "bool" ? false : null;
      continue;
    }
    switch (kind) {
      case "text":
        out[col] = String(v).slice(0, 1000);
        break;
      case "bool":
        out[col] = v === true || v === "true";
        break;
      case "date":
        out[col] = typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v) ? v : null;
        break;
      case "float": {
        const n = Number(v);
        out[col] = Number.isFinite(n) ? n : null;
        break;
      }
      case "int": {
        const n = Number(v);
        out[col] = Number.isFinite(n) ? Math.round(n) : null;
        break;
      }
    }
  }
  return out;
}

/** INSERT … ON CONFLICT (key) DO UPDATE for the given (already whitelisted) columns. */
export function buildUpsert(
  table: string,
  keyCol: string,
  keyVal: string,
  cols: Record<string, unknown>,
  extraSet = "",
): { text: string; params: unknown[] } {
  const names = Object.keys(cols);
  const params: unknown[] = [keyVal, ...names.map((n) => cols[n])];
  const insertCols = [keyCol, ...names].join(", ");
  const placeholders = params.map((_, i) => `$${i + 1}`).join(", ");
  const updates = names.map((n) => `${n} = excluded.${n}`);
  if (extraSet) updates.push(extraSet);
  const onConflict = updates.length ? `do update set ${updates.join(", ")}` : "do nothing";
  return {
    text: `insert into ${table} (${insertCols}) values (${placeholders}) on conflict (${keyCol}) ${onConflict} returning *`,
    params,
  };
}
