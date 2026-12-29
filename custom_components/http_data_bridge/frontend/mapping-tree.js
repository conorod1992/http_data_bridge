// An immutable node array lives for one draft. A new sample gets new indexes.
const indexes = new WeakMap();
const PAGE_SIZE = 80;

export function parentPath(path) {
  if (!path) return null;
  return path.slice(0, path.lastIndexOf("/"));
}

export function treeIndex(nodes) {
  if (indexes.has(nodes)) return indexes.get(nodes);
  const byPath = new Map();
  const children = new Map();
  let leaves = 0;
  let groups = 0;
  for (const node of nodes) {
    byPath.set(node.path, node);
    if (node.kind === "object" || node.kind === "array") {
      if (node.path) groups++;
    } else {
      leaves++;
    }
    const parent = parentPath(node.path);
    if (parent === null) continue;
    if (!children.has(parent)) children.set(parent, []);
    children.get(parent).push(node);
  }
  const index = { byPath, children, leaves, groups };
  indexes.set(nodes, index);
  return index;
}

export function searchNodes(nodes, query, expanded = new Set()) {
  const term = query.trim().toLowerCase();
  const openGroups = new Set();
  const results = nodes.filter((node) => {
    if (!node.path && ["object", "array"].includes(node.kind)) return false;
    // Nodes arrive in parent-first order. An expanded result already renders
    // its children, so those controls must not also appear at the top level.
    const nested = openGroups.has(parentPath(node.path));
    const matches = [node.path, node.label, node.suggested_name]
      .some((text) => text?.toLowerCase().includes(term));
    if ((nested || matches) && expanded.has(node.path)) openGroups.add(node.path);
    return matches && !nested;
  });
  // An exact pointer should stay on the first page even with many similar keys.
  const exact = results.findIndex((node) => node.path === query);
  if (exact > 0) results.unshift(...results.splice(exact, 1));
  return results;
}

export function visibleGroup(editor, key, nodes) {
  const limit = editor.visibleCounts?.get(key) || PAGE_SIZE;
  const visible = nodes.slice(0, limit);
  return { visible, more: nodes.length - visible.length };
}

export function showMore(editor, key) {
  editor.visibleCounts ??= new Map();
  editor.visibleCounts.set(key, (editor.visibleCounts.get(key) || PAGE_SIZE) + PAGE_SIZE);
}
