// Registers the app-shell service worker (ui/public/sw.js) in production builds only.
// The worker caches the shell and never caches /api/* state; see the header of sw.js.
export function registerShellWorker(): void {
  if (!import.meta.env.PROD || !('serviceWorker' in navigator)) return
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/ui/sw.js', { scope: '/ui/' })
      .catch((error: unknown) => console.warn('UARM shell worker not registered', error))
  })
}
