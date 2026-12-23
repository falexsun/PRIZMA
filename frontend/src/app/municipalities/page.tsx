"use client";

import { useRef, useState } from "react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, Download, ExternalLink, Eye, FileUp, Loader2, Pause, Play, RefreshCw, Search, X } from "lucide-react";
import { api } from "@/lib/api";
import { useMe } from "@/lib/useMe";
import { PageLayout } from "@/components/PageLayout";

interface District {
  id: number; name: string; rank: number | null; is_municipality: boolean;
  sources_count: number; checked_sources: number; error_sources: number;
  posts_count: number; posts_with_metrics: number; likes: number; comments: number;
  reposts: number; saves: number; views: number; si: number; average_si: number;
}
interface Source {
  id: number; name: string; source_url: string; is_active: boolean;
  message_id: number | null; last_checked_at: string | null; next_check_at: string | null; last_error: string | null;
  rank: number | null; posts_count: number; posts_with_metrics: number; likes: number;
  reposts: number; comments: number; saves: number; views: number; si: number; average_si: number;
}
interface ImportReport {
  rows: number; unique_sources: number; groups: number; municipalities: number;
  duplicates: number; shared_sources: number; created_sources: number; created_groups: number;
  added_memberships: number; dry_run: boolean; errors: { row: number; error: string }[];
}
const number = (value: number) => value.toLocaleString("ru-RU");
const date = (value: string | null) => value ? new Date(value).toLocaleString("ru-RU") : "Ещё не проверено";

export default function MunicipalitiesPage() {
  const { data: user } = useMe();
  const client = useQueryClient();
  const [scope, setScope] = useState("municipalities");
  const [period, setPeriod] = useState("30");
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<District | null>(null);
  const [page, setPage] = useState(1);
  const [sourceSearch, setSourceSearch] = useState("");
  const [sourceView, setSourceView] = useState("rating");
  const [modal, setModal] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [interval, setInterval] = useState(120);
  const [report, setReport] = useState<ImportReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const { data: groups = [], isLoading, error: loadError } = useQuery<District[]>({
    queryKey: ["municipalities", scope, period],
    queryFn: async () => (await api.get("/municipalities", { params: { scope, period } })).data,
    refetchInterval: 60000,
  });
  const sources = useQuery<{ items: Source[]; total: number }>({
    queryKey: ["municipality-sources", selected?.id, page, sourceSearch, period, sourceView],
    queryFn: async () => (await api.get(`/municipalities/${selected!.id}/sources`, { params: { page, search: sourceSearch, period, order: sourceView === "rating" ? "rating" : "name" } })).data,
    enabled: selected !== null, refetchInterval: 30000,
  });
  async function refresh() {
    await client.invalidateQueries({ queryKey: ["municipalities"] });
    await client.invalidateQueries({ queryKey: ["municipality-sources"] });
  }
  async function upload(chosen: File, preview: boolean) {
    setBusy(true); setError(null);
    try {
      const body = new FormData(); body.append("file", chosen);
      const { data } = await api.post<ImportReport>("/municipalities/import", body, { params: { dry_run: preview, interval } });
      setReport(data);
      if (!preview && !data.errors.length) {
        setNotice(`Импорт завершён: ${number(data.created_groups)} новых групп, ${number(data.created_sources)} новых сообществ, ${number(data.added_memberships)} привязок.`);
        await refresh();
      }
    } catch (e: any) { setError(e.response?.data?.detail || "Не удалось импортировать файл"); }
    finally { setBusy(false); }
  }
  async function exportRating() {
    try {
      const path = selected ? `/municipalities/${selected.id}/sources/export` : "/municipalities/export";
      const { data } = await api.get(path, { params: { period, scope, search: selected ? sourceSearch : undefined }, responseType: "blob" });
      const url = URL.createObjectURL(data); const a = document.createElement("a");
      a.href = url; a.download = selected ? `group_${selected.id}_rating_${period}.xlsx` : `municipalities_${period}.xlsx`; a.click(); URL.revokeObjectURL(url);
    } catch { setError("Не удалось выгрузить рейтинг"); }
  }
  async function checkGroup() {
    if (!selected) return;
    try { await api.post(`/municipalities/${selected.id}/check`); setNotice("Проверка сообществ запланирована"); await refresh(); }
    catch { setError("Не удалось запланировать проверку"); }
  }
  async function toggle(source: Source) {
    try { await api.patch(`/subscriptions/${source.id}`, { is_active: !source.is_active }); await refresh(); }
    catch { setError("Не удалось изменить мониторинг"); }
  }
  const visible = groups.filter(g => g.name.toLocaleLowerCase().includes(search.toLocaleLowerCase()));
  return <PageLayout user={user}>
    <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
      <h1 className="text-xl font-semibold">Муниципалитеты</h1>
      <div className="flex gap-2">
        <button className="btn secondary" title="Обновить" onClick={refresh}><RefreshCw className="h-4 w-4" /></button>
        <button className="btn secondary" title={selected ? "Выгрузить рейтинг сообществ" : "Выгрузить рейтинг МО"} onClick={exportRating}><Download className="h-4 w-4" />Excel</button>
        {user?.role === "admin" && <button className="btn primary" onClick={() => { setModal(true); setReport(null); setFile(null); setError(null); }}><FileUp className="h-4 w-4" />Импорт</button>}
      </div>
    </div>
    {(error || loadError) && <div role="alert" className="mb-4 rounded border border-red-300 bg-red-50 p-3 text-sm text-red-800">{error || "Не удалось загрузить муниципалитеты"}</div>}
    {notice && <div role="status" className="mb-4 flex items-center justify-between gap-3 border-l-4 border-emerald-500 bg-emerald-50 p-3 text-sm text-emerald-900">{notice}<button title="Закрыть" onClick={() => setNotice(null)}><X className="h-4 w-4" /></button></div>}
    <div className="mb-4 flex flex-wrap items-center gap-3 border-b border-slate-200 pb-4 dark:border-slate-700">
      <div role="tablist" aria-label="Тип групп" className="flex flex-wrap gap-1">
        {[["municipalities", "МО и ГО"], ["departments", "Ведомства"], ["all", "Все"]].map(([value, label]) =>
          <button role="tab" aria-selected={scope === value} key={value} onClick={() => { setScope(value); setSelected(null); }} className={`rounded px-3 py-2 text-sm ${scope === value ? "bg-blue-100 font-medium text-blue-800 dark:bg-blue-950 dark:text-blue-200" : "text-slate-500"}`}>{label}</button>)}
      </div>
      <select aria-label="Период рейтинга" className="w-36" value={period} onChange={e => { setPeriod(e.target.value); setPage(1); }}>
        <option value="7">7 дней</option><option value="30">30 дней</option><option value="90">90 дней</option><option value="all">Всё время</option>
      </select>
      <div className="relative min-w-48 flex-1"><Search className="absolute left-3 top-3 h-4 w-4 text-slate-400" /><input className="input pl-9" aria-label="Поиск МО" placeholder="Поиск МО" value={search} onChange={e => setSearch(e.target.value)} /></div>
    </div>
    <div className="mb-5 flex flex-wrap gap-x-8 gap-y-2 text-sm text-slate-500">
      <span>Групп <strong className="ml-2 text-slate-900 dark:text-slate-100">{number(groups.length)}</strong></span>
      <span>Сообществ в группах <strong className="ml-2 text-slate-900 dark:text-slate-100">{number(groups.reduce((sum, g) => sum + g.sources_count, 0))}</strong></span>
      <span>Публикаций с метриками <strong className="ml-2 text-slate-900 dark:text-slate-100">{number(groups.reduce((sum, g) => sum + g.posts_with_metrics, 0))}</strong></span>
    </div>
    {!selected && <div className="overflow-x-auto border-y border-slate-200 dark:border-slate-700">
      <table className="w-full text-sm">
        <thead className="table-header"><tr>{["Место", "МО / ведомство", "Сообществ", "Проверено", "С ошибками", "Постов", "С метриками", "Просмотры", "Si", "Средний Si"].map(h => <th className="table-header whitespace-nowrap" key={h}>{h}</th>)}</tr></thead>
        <tbody>
          {isLoading && <tr><td colSpan={10} className="p-6 text-center text-slate-500">Загрузка...</td></tr>}
          {!isLoading && !visible.length && <tr><td colSpan={10} className="p-6 text-center text-slate-500">Нет групп</td></tr>}
          {visible.map(g => <tr key={g.id} className="border-t border-slate-200 dark:border-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800">
            <td className="table-cell tabular-nums">{g.rank ?? "—"}</td>
            <td className="table-cell min-w-48 max-w-md"><button className="text-left font-medium text-blue-700 dark:text-blue-300" onClick={() => { setSelected(g); setSourceView("rating"); setPage(1); setSourceSearch(""); }}>{g.name}</button></td>
            {[g.sources_count, g.checked_sources, g.error_sources, g.posts_count, g.posts_with_metrics, g.views].map((n, i) => <td key={i} className={`table-cell tabular-nums ${i === 2 && n ? "text-red-600" : ""}`}>{number(n)}</td>)}
            <td className="table-cell font-semibold tabular-nums" title={!g.posts_with_metrics ? "Ожидает данных" : undefined}>{g.posts_with_metrics ? number(g.si) : "—"}</td>
            <td className="table-cell tabular-nums">{g.posts_with_metrics ? number(g.average_si) : "—"}</td>
          </tr>)}
        </tbody>
      </table>
    </div>}
    {selected && <section className="mt-8 border-t border-slate-200 pt-5 dark:border-slate-700">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3"><h2 className="text-lg font-semibold">{selected.name}</h2><div className="flex items-center gap-2"><button className="btn secondary" onClick={checkGroup}><RefreshCw className="h-4 w-4" />Проверить</button><button title="Закрыть сообщества" className="btn secondary" onClick={() => setSelected(null)}><X className="h-4 w-4" /></button></div></div>
      <div role="tablist" aria-label="Сообщества группы" className="mb-4 flex flex-wrap gap-1 border-b border-slate-200 pb-2 dark:border-slate-700">
        {[["rating", "Рейтинг сообществ"], ["monitoring", "Мониторинг"]].map(([value, label]) => <button key={value} role="tab" aria-selected={sourceView === value} onClick={() => { setSourceView(value); setPage(1); }} className={`rounded px-3 py-2 text-sm ${sourceView === value ? "bg-blue-100 font-medium text-blue-800 dark:bg-blue-950 dark:text-blue-200" : "text-slate-500"}`}>{label}</button>)}
      </div>
      <input className="input mb-3 max-w-md" aria-label="Поиск сообщества" placeholder="Поиск сообщества" value={sourceSearch} onChange={e => { setSourceSearch(e.target.value); setPage(1); }} />
      {sources.error && <p role="alert" className="mb-3 text-sm text-red-600">Не удалось загрузить сообщества</p>}
      <div className="overflow-x-auto"><table className="w-full text-sm"><thead className="table-header"><tr>
        {sourceView === "rating" && <th className="table-header">Место</th>}<th className="table-header">Сообщество</th>
        {sourceView === "rating" ? ["Публикаций", "С метриками", "Лайки", "Репосты", "Комментарии", "Сохранения", "Просмотры", "Si", "Средний Si"].map(h => <th key={h} className="table-header whitespace-nowrap">{h}</th>) : <><th className="table-header">Последняя проверка</th><th className="table-header">Состояние</th></>}
        <th className="table-header">Действия</th></tr></thead><tbody>
        {sources.isLoading && <tr><td className="p-4" colSpan={sourceView === "rating" ? 12 : 4}>Загрузка...</td></tr>}
        {!sources.isLoading && !sources.data?.items.length && <tr><td className="p-4 text-slate-500" colSpan={sourceView === "rating" ? 12 : 4}>Сообщества не найдены</td></tr>}
        {sources.data?.items.map(s => <tr key={s.id} className="border-t border-slate-200 dark:border-slate-700">
          {sourceView === "rating" && <td className="table-cell tabular-nums">{s.rank ?? "—"}</td>}
          <td className="table-cell min-w-64 max-w-lg break-words">{s.name}</td>
          {sourceView === "rating" ? <>
            {[s.posts_count, s.posts_with_metrics, s.likes, s.reposts, s.comments, s.saves, s.views].map((n, i) => <td key={i} className="table-cell tabular-nums">{number(n)}</td>)}
            <td className="table-cell font-semibold tabular-nums" title={!s.posts_with_metrics ? "Ожидает данных" : undefined}>{s.posts_with_metrics ? number(s.si) : "—"}</td>
            <td className="table-cell tabular-nums">{s.posts_with_metrics ? number(s.average_si) : "—"}</td>
          </> : <><td className="table-cell whitespace-nowrap">{date(s.last_checked_at)}</td>
            <td className="table-cell max-w-xs"><span className={s.last_error ? "text-red-600" : "text-slate-500"} title={s.last_error || undefined}>{!s.is_active ? "Приостановлено" : s.last_error || (s.last_checked_at ? "Мониторинг" : "В очереди")}</span></td></>}
          <td className="table-cell"><div className="flex gap-2"><a href={s.source_url} target="_blank" rel="noreferrer" title="Открыть сообщество"><ExternalLink className="h-4 w-4" /></a>{s.message_id && <Link href={`/messages/${s.message_id}`} title="Публикации и метрики"><Eye className="h-4 w-4" /></Link>}<button title={s.is_active ? "Приостановить" : "Возобновить"} onClick={() => toggle(s)}>{s.is_active ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}</button></div></td>
        </tr>)}
      </tbody></table></div>
      <div className="mt-4 flex items-center gap-3"><button title="Предыдущая страница" className="btn secondary disabled:opacity-40" disabled={page === 1} onClick={() => setPage(p => p - 1)}><ChevronLeft className="h-4 w-4" /></button><span className="text-sm">{page} / {Math.max(1, Math.ceil((sources.data?.total || 0) / 50))}</span><button title="Следующая страница" className="btn secondary disabled:opacity-40" disabled={page * 50 >= (sources.data?.total || 0)} onClick={() => setPage(p => p + 1)}><ChevronRight className="h-4 w-4" /></button><span className="text-sm text-slate-500">Всего {number(sources.data?.total || 0)}</span></div>
    </section>}
    {modal && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" role="dialog" aria-modal="true" aria-label="Импорт сообществ">
      <div className="max-h-[90vh] w-full max-w-xl overflow-y-auto rounded-lg bg-white p-6 shadow-xl dark:bg-slate-900">
        <div className="mb-5 flex items-center justify-between"><h2 className="text-lg font-semibold">Импорт сообществ</h2><button title="Закрыть" disabled={busy} onClick={() => setModal(false)}><X className="h-5 w-5" /></button></div>
        <input ref={input} type="file" accept=".xlsx" className="hidden" onChange={e => { const f = e.target.files?.[0]; if (f) { setFile(f); setReport(null); upload(f, true); } }} />
        <button className="btn secondary w-full" disabled={busy} onClick={() => input.current?.click()}><FileUp className="h-4 w-4 shrink-0" /><span className="truncate">{file?.name || "Выбрать Excel"}</span></button>
        <label className="mt-4 block text-sm">Интервал мониторинга<select className="mt-2 w-full" value={interval} disabled={busy} onChange={e => setInterval(Number(e.target.value))}>{[[60, "1 час"], [120, "2 часа"], [300, "5 часов"], [720, "12 часов"], [1440, "24 часа"]].map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
        {report && <dl className="my-5 grid grid-cols-2 gap-3 border-y border-slate-200 py-4 text-sm dark:border-slate-700">{[["Строк", report.rows], ["Уникальных сообществ", report.unique_sources], ["Групп", report.groups], ["Муниципалитетов", report.municipalities], ["Повторов строк", report.duplicates], ["Совместных привязок", report.shared_sources]].map(([label, value]) => <div key={label}><dt className="text-slate-500">{label}</dt><dd className="mt-1 font-semibold">{value}</dd></div>)}</dl>}
        {report?.errors.slice(0, 5).map(e => <p key={e.row} className="mb-2 text-sm text-red-600">Строка {e.row}: {e.error}</p>)}
        {error && <p role="alert" className="my-3 text-sm text-red-600">{error}</p>}
        <div className="mt-5 flex justify-end"><button className="btn primary" disabled={busy || !file || !report || report.errors.length > 0 || !report.dry_run} onClick={() => file && upload(file, false)}>{busy && <Loader2 className="h-4 w-4 animate-spin" />}{report && !report.dry_run ? "Импорт завершён" : "Импортировать"}</button></div>
      </div>
    </div>}
  </PageLayout>;
}
