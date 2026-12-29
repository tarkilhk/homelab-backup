import { Link } from 'react-router-dom'

export default function StatCard({ label, value, to }: {
  label: string
  value: string | number
  to?: string
}) {
  const fact = <>
    <div><span className="text-sm text-muted-foreground">{label}</span></div>
    <strong className="text-xl tabular-nums font-semibold">{value}</strong>
  </>
  return to ? <Link className="hover:underline" to={to}>{fact}</Link> : <div>{fact}</div>
}
