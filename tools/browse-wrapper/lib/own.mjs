// In-memory tab ownership, learned from tool results because the relay is
// still global. A tab is visible/callable only by the session that created it,
// a tab it opened as a popup, or a tab the user lent (lent tabs are shared).

import { parseTagged } from "./session.mjs";

function tabId(value) {
  if (Number.isInteger(value) && value >= 0) return value;
  if (typeof value === "string" && /^\d+$/.test(value)) return Number(value);
  return null;
}

export class Ownership {
  constructor() {
    /** @type {Map<number, string>} numeric tab id -> owning session tag */
    this.ownerByTab = new Map();
    /** @type {Set<number>} user-lent tabs, usable by any session */
    this.lent = new Set();
  }

  owner(tab) {
    const id = tabId(tab);
    return id === null ? undefined : this.ownerByTab.get(id);
  }

  /** Claim a tab for `tag`; never steal one another session already owns. */
  claim(tab, tag) {
    const id = tabId(tab);
    if (id === null) return;
    const current = this.ownerByTab.get(id);
    if (current === undefined || current === tag) this.ownerByTab.set(id, tag);
  }

  remove(tab) {
    const id = tabId(tab);
    if (id !== null) {
      this.ownerByTab.delete(id);
      this.lent.delete(id);
    }
  }

  isAllowed(tab, tag) {
    const id = tabId(tab);
    if (id === null) return false;
    return this.ownerByTab.get(id) === tag || this.lent.has(id);
  }

  /** Learn from `tabs list`/`status` rows before they are filtered. */
  learnRows(tag, rows) {
    if (!Array.isArray(rows)) return;
    for (const row of rows) {
      if (!row || typeof row !== "object") continue;
      const tab = tabId(row.tab);
      if (tab === null) continue;
      if (row.lent === true) {
        this.lent.add(tab);
        this.ownerByTab.delete(tab);
        continue;
      }
      const chosen = parseTagged(row.id);
      if (chosen?.tag === tag) this.claim(tab, tag);
      // A popup opened by a tab of this session belongs to this session.
      const opener = tabId(row.opener);
      if (opener !== null && this.ownerByTab.get(opener) === tag) this.claim(tab, tag);
    }
  }

  filterRows(tag, rows) {
    if (!Array.isArray(rows)) return [];
    return rows.filter((row) => {
      const tab = tabId(row?.tab);
      return tab !== null && (this.ownerByTab.get(tab) === tag || this.lent.has(tab));
    });
  }

  /**
   * Drop this session's claims for tabs an unfiltered list no longer shows:
   * the user or another agent closed them. A group-filtered list must not
   * reconcile, or it would forget every other group.
   */
  reconcile(tag, rows) {
    if (!Array.isArray(rows)) return;
    const present = new Set(rows.map((row) => tabId(row?.tab)).filter((tab) => tab !== null));
    for (const [tab, owner] of this.ownerByTab) {
      if (owner === tag && !present.has(tab)) this.ownerByTab.delete(tab);
    }
    for (const tab of this.lent) if (!present.has(tab)) this.lent.delete(tab);
  }

  unclaimMany(values) {
    if (!Array.isArray(values)) return;
    for (const value of values) this.remove(value && typeof value === "object" ? value.tab : value);
  }
}
