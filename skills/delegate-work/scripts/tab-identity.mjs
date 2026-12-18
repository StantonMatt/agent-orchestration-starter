// Chrome can return a new wrapper for an existing tab. Snapshot its public
// identity, including the browser namespace when the wrapper exposes it.
export function tabIdentity(tab) {
  const id = tab?.id;
  if (typeof id !== 'string' || !id) return null;
  const browserId = tab.browserId;
  return { id, browserId: typeof browserId === 'string' && browserId ? browserId : null };
}

export function sameTab(cached, tab, identity) {
  if (!cached) return false;
  if (!cached.tabIdentity || !identity) return cached.tab === tab;
  return cached.tabIdentity.id === identity.id && cached.tabIdentity.browserId === identity.browserId;
}
