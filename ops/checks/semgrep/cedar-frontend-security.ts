export function unsafeSanitizer(sanitizer: any, raw: string) {
  // ruleid: cedar-angular-bypass-security-trust
  return sanitizer.bypassSecurityTrustHtml(raw);
}

export function unsafeDom(el: HTMLElement, raw: string) {
  // ruleid: cedar-dom-innerhtml-sink
  el.innerHTML = raw;
  // ok: cedar-dom-innerhtml-sink
  el.textContent = raw;
}

export function unsafeTls() {
  // ruleid: cedar-insecure-tls-override
  process.env.NODE_TLS_REJECT_UNAUTHORIZED = '0';
}
