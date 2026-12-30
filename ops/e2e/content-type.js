// The media type of a JSON request body, shared by the REST suites and the k6 load tool. Node and k6
// both load this file, so it imports nothing.

/**
 * The servers read the body of a resource PATCH as an RFC 7396 merge patch. A PATCH of a user, or of
 * a resource's permissions, publication, version or annotations, takes plain JSON, as every other method does.
 */
export function jsonContentType(method, path) {
  const pathname = path.split('?')[0];
  const mergePatch = method === 'PATCH'
    && !pathname.startsWith('/users/')
    && !/\/(permissions|publication|version|annotations)$/.test(pathname);
  return mergePatch ? 'application/merge-patch+json' : 'application/json';
}
