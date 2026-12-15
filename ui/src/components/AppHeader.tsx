import { Menu, X } from 'lucide-react'

export function AppHeader({ settingsOpen, onToggle }: { settingsOpen: boolean; onToggle: () => void }) {
  return (
    <header className="flex items-center justify-between">
      <h1 className="text-[27px] font-bold tracking-tight">UARM</h1>
      <button type="button" onClick={onToggle} aria-label={settingsOpen ? 'Close settings' : 'Open settings'}
        className="grid size-11 place-items-center rounded-btn text-fg-2 hover:bg-interactive">
        {settingsOpen ? <X size={24} /> : <Menu size={24} />}
      </button>
    </header>
  )
}
