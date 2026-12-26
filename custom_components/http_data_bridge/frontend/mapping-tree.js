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

export function searchNodes(nodes, query) {
  const term = query.trim().toLowerCase();
  return nodes.filter((node) =>
    (node.path || !["object", "array"].includes(node.kind)) &&
    [node.path, node.label, node.suggested_name].some((text) => text?.toLowerCase().includes(term)),
  );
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
