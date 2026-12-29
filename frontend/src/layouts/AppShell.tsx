import { useRef, type PropsWithChildren } from 'react'
import { Link } from 'react-router-dom'
import { Menu, X } from 'lucide-react'
import { Toaster } from 'sonner'
import Sidebar from '../components/Sidebar'

export default function AppShell({ children }: PropsWithChildren) {
  const drawer = useRef<HTMLDialogElement>(null)
  const close = () => drawer.current?.close()
  return (
    <div className="min-h-screen lg:grid lg:grid-cols-[220px_minmax(0,1fr)]">
      <aside className="hidden lg:block sticky top-0 h-screen bg-[#112437]">
        <Sidebar />
      </aside>
      <dialog ref={drawer} aria-label="Navigation" className="fixed inset-y-0 left-0 m-0 h-dvh max-h-none w-68 bg-[#112437] backdrop:bg-black/50"
        onClick={event => { if (event.target === drawer.current) close() }}>
        <button aria-label="Close navigation" className="absolute top-4 right-1 p-3 text-white" onClick={close}>
          <X size={20} />
        </button>
        <Sidebar onNavigate={close} />
      </dialog>
      <div className="sticky top-0 z-40 flex items-center gap-2 bg-[#112437] px-2 py-1 text-white lg:hidden">
        <button aria-label="Toggle navigation" aria-haspopup="dialog" onClick={() => drawer.current?.showModal()} className="p-3">
          <Menu size={20} />
        </button>
        <Link to="/" className="font-semibold tracking-tight">Homelab Backup</Link>
      </div>
      <main className="mx-auto w-full max-w-[1600px] px-4 py-5 sm:p-6 xl:p-9">{children}</main>
      <Toaster richColors position="top-right" />
    </div>
  )
}
