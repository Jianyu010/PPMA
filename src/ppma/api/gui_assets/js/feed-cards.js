// Keyed card views for the home Feed (#1528): one <article> per item, patched in place.
//
// A background read (app traffic, a status change, an SSE heartbeat, a reconnect) must not
// rebuild what the owner is looking at. `feed.js` mounts the Feed's shell once; this module
// keeps the cards themselves stable. Each card is a fixed list of slots in DOM order — the
// title, the body, the answer controls, and so on. A slot is rebuilt only when its own
// fixed-order projection changes, so a new message elsewhere never re-enters a card, and a
// free-text answer keeps its textarea, its caret and its composition while it is typed.

/** A stable string for an ordered list of prime values (the display projection of one thing). */
export function sig(parts) {
  return JSON.stringify(parts);
}

/** One slot of a card, in DOM order: its key (stable identity), its projection, its builder. */
export function slot(key, projection, build) {
  return { key, projection, build };
}

/**
 * What one card shows, in a fixed field order (#1528 §6.2): the item's own displayed fields,
 * plus the local interaction state that changes what is drawn. Local maps are merged by the
 * caller before this runs, so a terminal answer the wire has not caught up with still counts.
 * Unknown fields never reach it, and object key order never matters.
 */
export function cardProjection(item, local = {}) {
  const answer = item.answer;
  return sig([
    item.id ?? null,
    item.kind ?? null,
    item.app ?? null,
    item.severity ?? null,
    item.title ?? null,
    typeof item.body === "string" ? item.body : null,
    item.status ?? null,
    item.created_at ?? null,
    item.decision_id ?? null,
    Array.isArray(item.options) ? item.options : null,
    item.allow_free_text ?? null,
    answer && typeof answer === "object" ? [answer.answer ?? null, answer.option_index ?? null] : (answer ?? null),
    item.expires_at ?? null,
    item.request_id ?? null,
    // A publication the target withheld (#2223): the card's Activate slot reads these, so a
    // record that settles while nothing else on the card changes still rebuilds it.
    item.promotion ?? null,
    item.delivery_id ?? null,
    item.target ?? null,
    local.pendingState ?? null,
    local.error ?? null,
    Boolean(local.detailsOpen),
    Boolean(local.whyOpen),
    Boolean(local.requestAnswered),
  ]);
}

/**
 * Reconcile a card's slots with its current projection. Slots whose projection is unchanged
 * keep their exact nodes; only changed ones are rebuilt, and nodes are then placed without
 * appending the ones already in place (so nothing detaches and no animation restarts).
 */
export function syncSlots(article, view, slots) {
  const nodes = [];
  const keys = new Set();
  for (const { key, projection, build } of slots) {
    keys.add(key);
    const current = view.slots.get(key);
    if (current && current.projection === projection) {
      nodes.push(current.node);
      continue;
    }
    const node = build();
    if (!node) {
      view.slots.delete(key);
      continue;
    }
    view.slots.set(key, { node, projection });
    nodes.push(node);
  }
  for (const key of [...view.slots.keys()]) if (!keys.has(key)) view.slots.delete(key);
  syncChildren(article, nodes);
}

/**
 * Make `parent` hold exactly `nodes`, in order, reusing the nodes that are already in place.
 * A node already at its position is never moved, so its focus, selection and CSS animation
 * survive; `remove()` is called only on nodes that really left.
 */
export function syncChildren(parent, nodes) {
  let index = 0;
  for (const node of nodes) {
    if (parent.children[index] !== node) parent.insertBefore(node, parent.children[index] ?? null);
    index += 1;
  }
  while (parent.children.length > index) {
    parent.children[parent.children.length - 1].remove();
  }
}
