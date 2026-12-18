// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// A start form built from the pack's params_schema (labels from x-labels / x-enum-labels).
import { pick, type JsonSchema, type Locale } from '../api'

export function defaults(schema: JsonSchema): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const [k, p] of Object.entries(schema.properties ?? {})) if (p.default !== undefined) out[k] = p.default
  return out
}

interface Props {
  schema: JsonSchema
  value: Record<string, unknown>
  locale: Locale
  onChange: (v: Record<string, unknown>) => void
}

export default function ParamsForm({ schema, value, locale, onChange }: Props) {
  const set = (k: string, v: unknown) => {
    const next = { ...value }
    if (v === '' || v === undefined || (Array.isArray(v) && !v.length)) delete next[k]
    else next[k] = v
    onChange(next)
  }
  return (
    <div className="form-grid">
      {Object.entries(schema.properties ?? {}).map(([key, p]) => {
        const label = pick(p['x-labels'], locale, key)
        if (p.type === 'array' && p.items?.enum) {
          const chosen = (value[key] as string[] | undefined) ?? []
          return (
            <label key={key} className="field wide">
              <span>{label}</span>
              <div className="chips">
                {p.items.enum.map((opt) => (
                  <button type="button" key={opt} className={chosen.includes(opt) ? 'toggle on' : 'toggle'}
                    onClick={() => set(key, chosen.includes(opt) ? chosen.filter((x) => x !== opt) : [...chosen, opt])}>
                    {pick(p['x-enum-labels']?.[opt], locale, opt)}
                  </button>
                ))}
              </div>
            </label>
          )
        }
        if (p.type === 'integer' || p.type === 'number') {
          return (
            <label key={key} className="field">
              <span>{label}</span>
              <input type="number" min={p.minimum} max={p.maximum} value={(value[key] as number | undefined) ?? ''}
                onChange={(e) => set(key, e.target.value === '' ? undefined : Number(e.target.value))} />
            </label>
          )
        }
        return (
          <label key={key} className="field">
            <span>{label}</span>
            <input type="text" maxLength={p.maxLength} value={(value[key] as string | undefined) ?? ''}
              onChange={(e) => set(key, e.target.value)} />
          </label>
        )
      })}
    </div>
  )
}
