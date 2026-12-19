// Word-boundary ADR relevance matcher (Fix F-014)

function escapeRegExp(str) {
  return String(str).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

const NEGATION_PREFIX_RE = /\b(?:no|not|denies|denied|without|negative\s+for|absent|ruled\s+out|no\s+evidence\s+of|no\s+signs?\s+of|free\s+of|resolved)\b/i;

/**
 * Matches a clinical term in text using non-alphanumeric word boundaries
 * and optional simple plural suffix (s/es), preventing substring false positives
 * such as "UTI" matching "Routine".
 */
export function hasWordBoundaryTerm(text, term) {
  const hay = String(text || "").toLowerCase().trim();
  const needle = String(term || "").toLowerCase().trim();
  if (!hay || !needle) return false;
  const tokens = needle.split(/\s+/).filter(Boolean).map(escapeRegExp);
  if (tokens.length === 0) return false;
  const patternBody = tokens.join("\\s+");
  const re = new RegExp(`(^|[^a-z0-9])${patternBody}(?:s|es)?(?=$|[^a-z0-9])`, "i");
  return re.test(hay);
}

/**
 * Matches a clinical term ONLY in non-negated clauses (e.g. rejects "no bleeding",
 * "denies bleeding", "without bleeding", "negative for bleeding", "no evidence of bleeding").
 * For mixed clauses like "no bleeding, mild bruising", returns false for bleeding and true for bruising.
 */
export function hasPositiveWordBoundaryTerm(text, term) {
  const hay = String(text || "").toLowerCase().trim();
  const needle = String(term || "").toLowerCase().trim();
  if (!hay || !needle) return false;
  const tokens = needle.split(/\s+/).filter(Boolean).map(escapeRegExp);
  if (tokens.length === 0) return false;
  const patternBody = tokens.join("\\s+");
  const re = new RegExp(`(^|[^a-z0-9])${patternBody}(?:s|es)?(?=$|[^a-z0-9])`, "i");
  const clauses = hay.split(/[.;,\n\r()]+|\b(?:but|however|and)\b/i);
  for (const rawClause of clauses) {
    const clause = rawClause.trim();
    if (!clause) continue;
    const match = re.exec(clause);
    if (!match) continue;
    const prefix = clause.slice(0, match.index + match[1].length);
    if (NEGATION_PREFIX_RE.test(prefix)) continue;
    return true;
  }
  return false;
}

export function filterRelevantADRs(adrList, labs, symptoms) {
  if (!Array.isArray(adrList)) return [];

  const labKeys = Object.keys(labs || {})
    .map((k) => k.trim().toLowerCase())
    .filter((k) => k.length >= 2);
  const noisyTerms = ["disease", "disorder", "syndrome", "condition", "abnormal", "unspecified"];
  const inrRaw = labs && (labs.INR ?? labs.inr);
  const hasNumericInr = inrRaw !== undefined && inrRaw !== null && Number.isFinite(Number(inrRaw));

  return adrList
    .filter((adr) => {
      if (!adr || typeof adr !== "object") return false;
      const ae = String(adr.adverse_effect || "").toLowerCase();
      if (noisyTerms.some((term) => hasWordBoundaryTerm(ae, term) && ae.length < 30)) return false;
      return true;
    })
    .map((adr) => {
      const ae = String(adr.adverse_effect || "").toLowerCase();
      const bleedNegated =
        (hasWordBoundaryTerm(ae, "bleed") || hasWordBoundaryTerm(ae, "bleeding") || hasWordBoundaryTerm(ae, "hemorrhage")) &&
        hasWordBoundaryTerm(symptoms, "bleeding") &&
        !hasPositiveWordBoundaryTerm(symptoms, "bleeding");
      const symptomMatch =
        hasPositiveWordBoundaryTerm(symptoms, ae) ||
        (hasWordBoundaryTerm(ae, "bleeding") && hasPositiveWordBoundaryTerm(symptoms, "bleeding")) ||
        (hasWordBoundaryTerm(ae, "bleed") && hasPositiveWordBoundaryTerm(symptoms, "bleed")) ||
        (hasWordBoundaryTerm(ae, "bruising") && hasPositiveWordBoundaryTerm(symptoms, "bruising"));
      const labMatch = labKeys.some((lab) => hasWordBoundaryTerm(ae, lab));
      const inrBleedMatch =
        hasNumericInr &&
        !bleedNegated &&
        (hasWordBoundaryTerm(ae, "bleed") || hasWordBoundaryTerm(ae, "bleeding") || hasWordBoundaryTerm(ae, "hemorrhage"));
      const relevant = symptomMatch || labMatch || inrBleedMatch;
      return { ...adr, relevant };
    })
    .sort((a, b) => (b.relevant ? 1 : 0) - (a.relevant ? 1 : 0));
}
