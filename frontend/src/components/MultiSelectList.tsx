import { cn } from '../lib/cn'

export type MultiSelectOption = { value: string; label: string }

type Props = {
  options: MultiSelectOption[]
  values: string[]
  onChange: (nextValues: string[]) => void
  className?: string
  ariaLabel?: string
  onItemDoubleClick?: (value: string) => void
}

export default function MultiSelectList({ options, values, onChange, className, ariaLabel, onItemDoubleClick }: Props) {
  const toggle = (value: string) => {
    const has = values.includes(value)
    onChange(has ? values.filter((v) => v !== value) : [...values, value])
  }

  return (
    <div
      role="listbox"
      aria-multiselectable={true}
      aria-label={ariaLabel}
      className={cn('border rounded bg-background min-h-[8rem] max-h-64 overflow-auto p-1 focus:outline-none focus-visible:ring-2 ring-[hsl(var(--accent))]', className)}
    >
      {options.map((opt, index) => {
        const selected = values.includes(opt.value)
        return (
          <div
            key={opt.value}
            role="option"
            aria-selected={selected}
            tabIndex={index === 0 ? 0 : -1}
            onKeyDown={event => {
              const item = event.currentTarget
              switch (event.key) {
                case " ": case "Enter": toggle(opt.value); break
                case "ArrowDown": (item.nextElementSibling as HTMLElement)?.focus(); break
                case "ArrowUp": (item.previousElementSibling as HTMLElement)?.focus(); break
                case "Home": (item.parentElement?.firstElementChild as HTMLElement)?.focus(); break
                case "End": (item.parentElement?.lastElementChild as HTMLElement)?.focus(); break
                default: return
              }
              event.preventDefault()
            }}
            onClick={() => toggle(opt.value)}
            onDoubleClick={() => onItemDoubleClick?.(opt.value)}
            className={cn(
              'px-3 py-2.5 rounded wrap-anywhere cursor-pointer select-none',
              selected ? 'bg-[hsl(var(--accent)/.22)] text-foreground font-semibold' : 'hover:bg-[hsl(var(--accent)/.10)]'
            )}
          >
            {opt.label}
          </div>
        )
      })}
    </div>
  )
}


