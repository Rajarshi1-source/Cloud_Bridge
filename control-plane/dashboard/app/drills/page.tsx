import Link from "next/link";

import { api, type Drills } from "../../lib/api";
import { asOf, count, NO_DATA, number } from "../../lib/format";

export const dynamic = "force-dynamic";

const seconds = (value: number | null) => (value === null ? NO_DATA : `${value} s`);
const TONE: Record<string, string> = { completed: "good", running: "warn", aborted: "warn", rolled_back: "bad" };

export default async function Page({ searchParams }: { searchParams: Promise<{ env?: string }> }) {
  const { env } = await searchParams;
  const d = await api<Drills>(`/drills${env ? `?env=${encodeURIComponent(env)}` : ""}`);
  return (
    <>
      <header className="page">
        <h1>Evacuation drills, environment {d.env}</h1>
        <p className="asof">as of {asOf(d.as_of)}</p>
      </header>

      {d.drills.length === 0 ? (
        <p className="panel none">{NO_DATA}: no drill has run in this environment.</p>
      ) : (
        <section className="panel">
          <h2>Can the other cell take everything, and how fast?</h2>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Started</th><th>From</th><th>To</th><th>Outcome</th>
                  <th className="num">Capacity ratio</th><th className="num">Shift</th><th className="num">Failback</th>
                  <th className="num">Highest burn</th><th className="num">Requests</th><th className="num">5xx</th>
                </tr>
              </thead>
              <tbody>
                {d.drills.map((r) => (
                  <tr key={r.id}>
                    <td><Link href={`/drills/${r.id}`}>{asOf(r.started_at)}</Link></td>
                    <td>{r.from_cell}</td>
                    <td>{r.to_cell}</td>
                    <td className={TONE[r.outcome] ?? ""}>{r.outcome}</td>
                    <td className="num">{number(r.capacity_ratio)}</td>
                    <td className="num">{seconds(r.shift_seconds)}</td>
                    <td className="num">{seconds(r.failback_seconds)}</td>
                    <td className="num">{number(r.burn_rate_max)}</td>
                    <td className="num">{count(r.requests_during)}</td>
                    <td className="num">{count(r.errors_during)}</td>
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
