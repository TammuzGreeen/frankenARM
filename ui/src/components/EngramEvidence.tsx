import { engramLine, evidenceModel, FINDING_NAMES, informative, shown, workflowLine, type Evidence } from '../lib/engram'
import { Pre } from './ui'

const engineLine = (e: Evidence) => {
  const name = String(e.model ?? '').split(':')[0]
  if (e.error) return `${name}: no result (${e.error})`
  const values = Object.entries(e.fields ?? {}).filter(([, v]) => informative(v)).map(([k, v]) => `${FINDING_NAMES[k] ?? k} ${shown(v)}`)
  return `${name}: ${values.join(', ') || 'nothing read'}`
}

/** One primary engine (Workflow E stages), Engram in place of Engine 2, the fallback, and what UARM accepted. */
export function EngramEvidence({ evidence }: { evidence: Evidence }) {
  const engines = ((evidence.recognition ?? []) as unknown[]).filter((r): r is Evidence => !!r && typeof r === 'object')
  const { primary, history, columns, keys, engram, decision } = evidenceModel(evidence, engines)
  if (!primary && !engram && !history.length && !decision.unresolved?.length) return null
  const workflow = workflowLine(primary)
  return (
    <div className="mt-4 grid gap-2 text-[13px]" data-testid="engram-evidence">
      <h4 className="text-[14px] font-semibold">Identity evidence</h4>
      {primary?.error && <p className="text-err">{primary.model}: {primary.error}</p>}
      {keys.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[32rem] border-collapse text-left">
            <thead><tr><th className="p-1 font-medium text-fg-muted">Field</th>
              {columns.map(c => <th key={c.name} className="p-1 font-medium text-fg-muted">{c.name}</th>)}</tr></thead>
            <tbody>{keys.map(k => (
              <tr key={k} className="border-t border-border"><th className="p-1 font-medium">{FINDING_NAMES[k]}</th>
                {columns.map(c => { const v = c.get(k); return <td key={c.name} className="p-1">{informative(v) ? shown(v) : '—'}</td> })}</tr>
            ))}</tbody>
          </table>
        </div>
      )}
      {workflow && <p className="text-fg-2">{workflow}</p>}
      {primary && primary.ocr?.length > 0 && (
        <details><summary className="min-h-8 cursor-pointer text-fg-2">OCR transcription ({primary.ocr[0].ocr || 'OCR'}) — independent support for literal fields</summary>
          <pre className="mt-1 whitespace-pre-wrap break-words text-[12px]">{primary.ocr.map((r: Evidence) => r.raw_text).join('\n')}</pre></details>
      )}
      {engram && <p className="text-fg-2" data-testid="engram-line">{engramLine(engram)}</p>}
      {!!decision.unresolved?.length && <p className="text-err">Remaining contradictions: {decision.unresolved.join(', ')}</p>}
      {Object.entries(decision.overruled ?? {}).map(([field, losers]) => (
        <p key={field} className="text-fg-2">{FINDING_NAMES[field] ?? field}: {losers.map(r => `${shown(r.value)} (${r.engine})`).join(', ')} overruled by stronger evidence</p>
      ))}
      {!!decision.insufficient?.length && <p className="text-fg-2">Not yet sufficient: {decision.insufficient.join('; ')}</p>}
      {history.length > 0 && (
        <details><summary className="min-h-8 cursor-pointer text-fg-2">Historical Engine 2 results (audit only; no longer used for decisions)</summary>
          {history.map((e, i) => <p key={i} className="mt-1">{e.model ? engineLine(e) : <Pre value={e} />}</p>)}</details>
      )}
    </div>
  )
}
