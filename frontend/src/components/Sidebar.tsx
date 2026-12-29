import { Link, NavLink, useLocation } from 'react-router-dom'
import { DatabaseBackup, LayoutDashboard, Target, CalendarClock, History, Settings, FolderTree, Wrench, Tags } from 'lucide-react'

const groups = [
  { header: 'Monitor', items: [
    { to: '/', label: 'Dashboard', icon: LayoutDashboard },
    { to: '/runs', label: 'Runs', icon: History },
  ] },
  { header: 'Manage', items: [
    { to: '/jobs', label: 'Jobs', icon: CalendarClock },
    { to: '/targets', label: 'Targets', icon: Target },
    { to: '/groups', label: 'Groups', icon: FolderTree },
    { to: '/tags', label: 'Tags', icon: Tags },
  ] },
  { header: 'System', items: [
    { to: '/maintenance-jobs', label: 'Maintenance Jobs', icon: Wrench },
    { to: '/options', label: 'Options', icon: Settings },
  ] },
]

export default function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const { pathname } = useLocation()
  return (
    <nav aria-label="Main" className="h-full overflow-y-auto px-3 pb-8 text-slate-300">
      <Link to="/" className="flex items-center gap-2 h-20 pl-2 text-white font-semibold tracking-tight" onClick={onNavigate}>
        <DatabaseBackup className="size-7 text-teal-300" /> Homelab Backup
      </Link>
      {groups.map(({ header, items }) => (
        <div key={header} className="mt-5 first-of-type:mt-1">
          <p className="px-3 py-2 text-[11px] font-semibold uppercase tracking-[.14em] text-slate-400">{header}</p>
          {items.map(({ to, label, icon: Icon }) => (
            <NavLink key={to} to={to} end onClick={onNavigate}
              className={({ isActive }) =>
                'flex items-center gap-3 rounded-lg px-3 py-3 text-[15px] font-medium ' +
                (isActive || (to === '/jobs' && /^\/targets\/\d+\/jobs\/?$/.test(pathname))
                  ? 'bg-white/12 text-white [&>svg]:text-teal-300'
                  : 'hover:bg-white/6 hover:text-white')}>
              <Icon size={18} aria-hidden />{label}
            </NavLink>
          ))}
        </div>
      ))}
    </nav>
  )
}
