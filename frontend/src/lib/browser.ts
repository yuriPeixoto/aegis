/** Full page load (not a router navigation). Its own module so tests can replace it. */
export function hardNavigate(url: string): void {
  window.location.assign(url)
}
