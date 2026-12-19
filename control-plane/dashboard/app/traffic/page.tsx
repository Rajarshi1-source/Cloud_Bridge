import Link from "next/link";

import { api, type TrafficChanges } from "../../lib/api";
import { asOf, NO_DATA, weights } from "../../lib/format";

export const dynamic = "force-dynamic";

const TONE: Record<string, string> = { break_glass: "bad", evacuation: "warn", drill: "warn", failback: "warn" };

export default async function Page() {
  const t = await api<TrafficChanges>("/traffic-changes");
  return (
    <>
      <header className="page">
        <h1>Traffic weights</h1>
        <p className="asof">as of {asOf(t.as_of)}</p>
      </header>

      {t.changes.length === 0 ? (
        <p className="panel none">{NO_DATA}: no weight change has been recorded.</p>
      ) : (
        <section className="panel">
          <h2>Every change, with who made it</h2>
          <div className="scroll">
            <table>
              <thead>
                <tr><th>Applied</th><th>Weights</th><th>Source</th><th>Change</th></tr>
              </thead>
              <tbody>
                {t.changes.map((c) => (
                  <tr key={c.id}>
                    <td>{asOf(c.applied_at)}</td>
                    <td>{weights(c.weights)}</td>
                    <td className={TONE[c.source] ?? ""}>{c.source}</td>
                    <td>
                      {c.drill_id ? <Link href={`/drills/${c.drill_id}`}>drill</Link> : null}
                      {c.pr_url ? <a href={c.pr_url}>pull request</a> : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </>
  );
}
