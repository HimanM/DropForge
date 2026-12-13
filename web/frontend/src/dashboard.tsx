import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react"
import {
  ArrowsClockwiseIcon,
  BroadcastIcon,
  CaretDownIcon,
  CaretUpIcon,
  CheckCircleIcon,
  ChartLineUpIcon,
  ClockIcon,
  DiscordLogoIcon,
  FloppyDiskIcon,
  GameControllerIcon,
  GearIcon,
  GiftIcon,
  GithubLogoIcon,
  GlobeIcon,
  HouseIcon,
  KeyIcon,
  LinkSimpleIcon,
  ListChecksIcon,
  MagnifyingGlassIcon,
  MoonIcon,
  CoinsIcon,
  PaperPlaneTiltIcon,
  PlayIcon,
  PlusIcon,
  PowerIcon,
  SignOutIcon,
  StopIcon,
  SunIcon,
  TerminalWindowIcon,
  TrashIcon,
  UploadSimpleIcon,
  UsersIcon,
  WarningIcon,
  WifiHighIcon,
} from "@phosphor-icons/react"
import { AnimatePresence, motion, useReducedMotion } from "motion/react"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Progress, ProgressLabel } from "@/components/ui/progress"
import { Separator } from "@/components/ui/separator"
import { Skeleton } from "@/components/ui/skeleton"
import { Switch } from "@/components/ui/switch"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { cn } from "@/lib/utils"
import { filterCampaigns, type CampaignFilter, type RewardFilter } from "@/lib/campaigns"
import { filterLogs, logCategories, type LogFilter } from "@/lib/logs"
import type { Campaign, Drop, MinerState, NotificationSettings, Prediction, PredictionSettings, SessionMeta, Settings } from "@/types"

type Props = {
  session: SessionMeta
  onSignedOut: () => void
}

type Tab = "overview" | "campaigns" | "channels" | "games" | "predictions" | "settings" | "logs"

type SettingsChange = <K extends keyof Settings>(key: K, value: Settings[K]) => void
type NotificationDraft = Pick<NotificationSettings, "enabled" | "notify_claimed" | "notify_new_drops" | "notify_status" | "notify_operational" | "notify_auth"> & { webhook_url: string }
type NotificationChange = <K extends keyof NotificationDraft>(key: K, value: NotificationDraft[K]) => void

const PRIORITY_ONLY = "Priority list only"
const DEFAULT_PREDICTIONS: PredictionSettings = {
  auto_bet: false, always_bet_underdog: false, dry_run: true, risk_level: 0, min_stake: -1, max_stake: 1000, reserve: 1000,
  min_users: 25, min_pool: 2000, edge_percent: 5, short_window_seconds: 300,
  short_lead_seconds: 2, long_delay_seconds: 90, long_lead_seconds: 0,
}

const EMPTY_STATE: MinerState = {
  status: "Loading",
  icon_state: "idle",
  miner: { running: false, last_error: "" },
  login: { status: "", user_id: "-", activation_url: "", user_code: "" },
  current_drop: {},
  channels: [],
  campaigns: [],
  websockets: [],
  settings: {},
  predictions: [],
  notifications: {},
  selected_channel_id: null,
  logs: [],
}

async function readResponse(response: Response) {
  const body = await response.json().catch(() => ({}))
  if (!response.ok) {
    const error = new Error(body.error || "The server could not complete that request.")
    Object.assign(error, { status: response.status })
    throw error
  }
  return body
}

function statusTone(status: string) {
  const value = status.toLowerCase()
  if (value.includes("active") || value.includes("online") || value.includes("watch") || value.includes("win")) return "text-emerald-600 dark:text-emerald-400"
  if (value.includes("upcoming") || value.includes("pending")) return "text-amber-600 dark:text-amber-400"
  if (value.includes("expired") || value.includes("offline") || value.includes("error") || value.includes("cancel") || value.includes("lose")) return "text-red-600 dark:text-red-400"
  return "text-muted-foreground"
}

function percent(value = 0) {
  return `${Math.round(value * 1000) / 10}%`
}

function Metric({ label, value, icon }: { label: string; value: string | number; icon: ReactNode }) {
  return (
    <div className="min-w-0 border-l border-border pl-4">
      <div className="mb-1 flex items-center gap-1.5 text-muted-foreground">{icon}<span className="text-xs">{label}</span></div>
      <p className="truncate text-xl font-semibold tracking-tight tabular-nums">{value}</p>
    </div>
  )
}

export function Dashboard({ session, onSignedOut }: Props) {
  const reduce = useReducedMotion()
  const [state, setState] = useState<MinerState>(EMPTY_STATE)
  const [loading, setLoading] = useState(true)
  const [tab, setTab] = useState<Tab>("overview")
  const [busy, setBusy] = useState("")
  const [error, setError] = useState("")
  const [settingsDraft, setSettingsDraft] = useState<Partial<Settings>>({})
  const [settingsDirty, setSettingsDirty] = useState(false)
  const [notificationDraft, setNotificationDraft] = useState<NotificationDraft>({ enabled: false, notify_claimed: true, notify_new_drops: true, notify_status: true, notify_operational: false, notify_auth: true, webhook_url: "" })
  const [notificationDirty, setNotificationDirty] = useState(false)
  const [notificationMessage, setNotificationMessage] = useState("")
  const [theme, setTheme] = useState<"light" | "dark">(() => {
    const saved = localStorage.getItem("dropforge-theme")
    return saved === "light" || saved === "dark"
      ? saved
      : window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"
  })

  const api = useCallback(async (path: string, options: RequestInit = {}) => {
    const headers = new Headers(options.headers)
    if (options.body) headers.set("Content-Type", "application/json")
    if (options.method && options.method !== "GET") headers.set("X-CSRF-Token", session.csrf_token)
    try {
      return await readResponse(await fetch(path, { ...options, headers }))
    } catch (reason) {
      if (reason instanceof Error && (reason as Error & { status?: number }).status === 401) onSignedOut()
      throw reason
    }
  }, [onSignedOut, session.csrf_token])

  const load = useCallback(async (quiet = false) => {
    try {
      const next = await api("/api/state")
      setState(next as MinerState)
      setError("")
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not reach the server.")
    } finally {
      if (!quiet) setLoading(false)
    }
  }, [api])

  useEffect(() => {
    load()
    const timer = window.setInterval(() => load(true), 2500)
    const refresh = () => load(true)
    window.addEventListener("focus", refresh)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener("focus", refresh)
    }
  }, [load])

  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark")
    localStorage.setItem("dropforge-theme", theme)
  }, [theme])

  useEffect(() => {
    if (!settingsDirty) setSettingsDraft(state.settings.priority_mode === PRIORITY_ONLY ? state.settings : { ...state.settings, farm_unlinked: false })
  }, [settingsDirty, state.settings])

  useEffect(() => {
    if (!notificationDirty) setNotificationDraft({
      enabled: Boolean(state.notifications.enabled),
      notify_claimed: state.notifications.notify_claimed ?? true,
      notify_new_drops: state.notifications.notify_new_drops ?? true,
      notify_status: state.notifications.notify_status ?? true,
      notify_operational: Boolean(state.notifications.notify_operational),
      notify_auth: state.notifications.notify_auth ?? true,
      webhook_url: "",
    })
  }, [notificationDirty, state.notifications])

  async function runAction(name: string, path: string, options: RequestInit = { method: "POST" }) {
    setBusy(name)
    setError("")
    try {
      await api(path, options)
      await load(true)
      return true
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Action failed.")
      return false
    } finally {
      setBusy("")
    }
  }

  async function logout() {
    await runAction("logout", "/api/logout")
    onSignedOut()
  }

  async function resetTwitch() {
    if (await runAction("invalidate", "/api/miner/invalidate-auth")) setTab("overview")
  }

  async function deviceLogin() {
    if (await runAction("device-login", "/api/twitch/device-login")) setTab("overview")
  }

  async function importTwitch(token: string) {
    setBusy("import-token")
    setError("")
    try {
      await api("/api/twitch/import-token", { method: "POST", body: JSON.stringify({ token }) })
      await load(true)
      setTab("overview")
      return true
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Twitch token could not be imported.")
      return false
    } finally {
      setBusy("")
    }
  }

  async function importTwitchRedirect(redirectUrl: string) {
    setBusy("android-login")
    setError("")
    try {
      await api("/api/twitch/android-login", { method: "POST", body: JSON.stringify({ redirect_url: redirectUrl }) })
      await load(true)
      setTab("overview")
      return true
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Twitch mobile login could not be imported.")
      return false
    } finally {
      setBusy("")
    }
  }

  function changeSetting<K extends keyof Settings>(key: K, value: Settings[K]) {
    setSettingsDraft((current) => ({ ...current, [key]: value }))
    setSettingsDirty(true)
  }

  async function saveSettings(reload: boolean) {
    const name = reload ? "settings-reload" : "settings"
    setBusy(name)
    setError("")
    try {
      await api("/api/settings", { method: "PUT", body: JSON.stringify(settingsDraft) })
      if (reload) await api("/api/miner/reload", { method: "POST" })
      setSettingsDirty(false)
      await load(true)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Settings could not be saved.")
    } finally {
      setBusy("")
    }
  }

  function changeNotification<K extends keyof NotificationDraft>(key: K, value: NotificationDraft[K]) {
    setNotificationDraft((current) => ({ ...current, [key]: value }))
    setNotificationDirty(true)
    setNotificationMessage("")
  }

  async function saveNotifications() {
    setBusy("notifications")
    setError("")
    try {
      const payload: Partial<NotificationDraft> = { ...notificationDraft }
      if (!payload.webhook_url?.trim()) delete payload.webhook_url
      await api("/api/notifications", { method: "PUT", body: JSON.stringify(payload) })
      setNotificationDirty(false)
      setNotificationMessage("Discord settings saved.")
      await load(true)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Discord settings could not be saved.")
    } finally {
      setBusy("")
    }
  }

  async function testNotifications() {
    setBusy("notifications-test")
    setError("")
    try {
      await api("/api/notifications/test", { method: "POST" })
      setNotificationMessage("Test message sent to Discord.")
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Discord test failed.")
    } finally {
      setBusy("")
    }
  }

  async function removeNotifications() {
    setBusy("notifications-remove")
    setError("")
    try {
      await api("/api/notifications", { method: "PUT", body: JSON.stringify({ webhook_url: "" }) })
      setNotificationDirty(false)
      setNotificationMessage("Discord webhook removed.")
      await load(true)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Discord webhook could not be removed.")
    } finally {
      setBusy("")
    }
  }

  const online = state.channels.filter((channel) => channel.status.toLowerCase().includes("online")).length
  const active = state.campaigns.filter((campaign) => campaign.active && !campaign.finished).length
  const current = state.current_drop
  const watching = state.channels.find((channel) => channel.watching)
  const watchingPoints = watching
    ? state.predictions.find((prediction) => String(prediction.channel_id) === watching.iid)
    : undefined
  const lastPointClaim = watching
    ? [...state.logs].reverse().find((line) => line.includes(`Claimed channel points bonus on ${watching.name}.`))
    : undefined
  const watchedIsPriority = Boolean(watching && state.settings.streamers?.some((name) => name.toLowerCase() === watching.name.toLowerCase()))
  const betting = state.settings.predictions?.auto_bet
    ? state.settings.predictions.dry_run ? "Dry run" : "Armed"
    : "Off"
  const campaignSource = state.campaign_source === "twitch" ? "Twitch internal"
    : state.campaign_source === "third_party" ? "Catalogue fallback"
      : state.campaign_source === "unavailable" ? "Unavailable" : "Discovering"
  const latestPointEvent = [...state.logs].reverse().find((line) => /(?:Claimed channel points bonus|Earned [\d,]+ channel points)/i.test(line))
  const pointEventRef = useRef<string | null>(null)
  const [pointNotice, setPointNotice] = useState("")

  useEffect(() => {
    if (pointEventRef.current === null) {
      pointEventRef.current = latestPointEvent || ""
      return
    }
    if (!latestPointEvent || latestPointEvent === pointEventRef.current) return
    pointEventRef.current = latestPointEvent
    setPointNotice(latestPointEvent.replace(/^\d\d:\d\d:\d\d:\s*/, ""))
    const timer = window.setTimeout(() => setPointNotice(""), 3000)
    return () => window.clearTimeout(timer)
  }, [latestPointEvent])

  const nav: { value: Tab; label: string; icon: ReactNode }[] = [
    { value: "overview", label: "Overview", icon: <HouseIcon /> },
    { value: "campaigns", label: "Campaigns", icon: <GiftIcon /> },
    { value: "channels", label: "Channels", icon: <BroadcastIcon /> },
    { value: "games", label: "Games", icon: <GameControllerIcon /> },
    { value: "predictions", label: "Predictions", icon: <ChartLineUpIcon /> },
    { value: "settings", label: "Settings", icon: <GearIcon /> },
    { value: "logs", label: "Logs", icon: <TerminalWindowIcon /> },
  ]

  return (
    <main className="flex h-[100dvh] min-h-[100dvh] flex-col overflow-hidden bg-background text-foreground">
      <header className="z-40 shrink-0 border-b border-border/80 bg-background">
        <div className="mx-auto flex h-16 max-w-[1500px] items-center gap-3 px-4 sm:px-6">
          <img className="size-9 rounded-xl ring-1 ring-border" src="/favicon-v2.png" alt="DropForge icon" />
          <div className="min-w-0">
            <p className="truncate font-semibold leading-tight tracking-tight">DropForge</p>
            <p className="truncate text-[11px] text-muted-foreground">Self-hosted drops miner</p>
          </div>
          <div className="ml-auto flex items-center gap-2">
            <Badge className="hidden md:inline-flex" variant="secondary" title="Campaign discovery source">Campaigns · {campaignSource}</Badge>
            <Badge className={cn("hidden sm:inline-flex", state.miner.running ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" : "bg-muted text-muted-foreground")} variant="secondary">
              {state.miner.running ? "Miner running" : "Miner stopped"}
            </Badge>
            <Button aria-label={`Use ${theme === "dark" ? "light" : "dark"} theme`} size="icon" variant="ghost" onClick={() => setTheme(theme === "dark" ? "light" : "dark")}>{theme === "dark" ? <SunIcon /> : <MoonIcon />}</Button>
            <Button aria-label="Log out" size="icon" variant="ghost" disabled={busy === "logout"} onClick={logout}><SignOutIcon /></Button>
          </div>
        </div>
      </header>

      <Tabs value={tab} onValueChange={(value) => setTab(value as Tab)} className="mx-auto min-h-0 w-full max-w-[1500px] flex-1 flex-col overflow-hidden px-4 sm:px-6">
        <div className="z-30 -mx-4 shrink-0 overflow-x-auto border-b border-border/70 bg-background px-4 sm:-mx-6 sm:px-6">
          <TabsList className="h-12 w-max gap-2 bg-transparent p-0" variant="line">
            {nav.map((item) => <TabsTrigger key={item.value} value={item.value} className="h-11 gap-2 px-3" aria-label={item.label}>{item.icon}<span className="hidden sm:inline">{item.label}</span></TabsTrigger>)}
          </TabsList>
        </div>

        {error && <div className="mt-4 flex shrink-0 items-start gap-2 rounded-xl border border-red-500/25 bg-red-500/8 p-3 text-sm text-red-700 dark:text-red-300" role="alert"><WarningIcon className="mt-0.5 shrink-0" />{error}</div>}

        {state.auth_alert?.message && <div className="scrollbar-theme mt-3 flex max-h-36 shrink-0 flex-wrap items-center gap-3 overflow-y-auto rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-sm" role="alert">
          <WarningIcon className="size-5 shrink-0 text-amber-600 dark:text-amber-400" />
          <div className="min-w-0 flex-1"><p className="font-semibold">{state.auth_alert.requires_login ? "Twitch login needs attention" : "Twitch authentication issue"}</p><p className="mt-1 text-xs leading-relaxed text-muted-foreground">{state.auth_alert.message}</p></div>
          <Button size="sm" variant="outline" onClick={async () => { setTab(state.auth_alert?.requires_login ? "overview" : "logs"); if (state.auth_alert?.requires_login && !state.miner.running) await runAction("start", "/api/miner/start") }}>{state.auth_alert.requires_login ? "Open login" : "View logs"}</Button>
          {state.auth_alert.requires_login && state.login.activation_url && <a className="inline-flex h-7 items-center gap-1.5 rounded-lg bg-primary px-2.5 text-xs font-medium text-primary-foreground" href={state.login.activation_url} target="_blank" rel="noreferrer">Activate on Twitch<LinkSimpleIcon /></a>}
        </div>}

        <TabsContent value="overview" className="scrollbar-theme min-h-0 overflow-y-auto py-5 pr-1">
          {loading ? <OverviewSkeleton /> : (
            <motion.div initial={reduce ? false : { opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} className="space-y-5 pb-1">
              <section className="grid overflow-hidden rounded-2xl border border-border bg-card lg:grid-cols-[minmax(0,1fr)_280px]">
                <div className="order-2 flex min-h-60 flex-col justify-between p-5 lg:order-1">
                  <div>
                    <div className="mb-5 flex flex-wrap items-center gap-2">
                      <Badge variant="secondary" className={statusTone(state.status)}>{state.status}</Badge>
                      {state.login.user_id !== "-" && <span className="text-xs text-muted-foreground">Twitch user {state.login.user_id}</span>}
                    </div>
                    <h1 className="max-w-2xl text-3xl font-semibold leading-tight tracking-[-0.04em]">
                      {state.miner.running ? (current.game && current.game !== "..." ? current.game : "Miner is finding the next drop") : "Miner is ready when you are"}
                    </h1>
                    <p className="mt-3 max-w-xl text-sm leading-relaxed text-muted-foreground">
                      {state.miner.running ? (current.campaign || "Inventory and channel state update automatically.") : "Start mining without restarting the web control room."}
                    </p>
                  </div>

                  <div className="mt-6 flex flex-wrap gap-2">
                    {state.miner.running ? (
                      <Button variant="destructive" disabled={busy === "stop"} onClick={() => runAction("stop", "/api/miner/stop")}><StopIcon data-icon="inline-start" />{busy === "stop" ? "Stopping" : "Stop miner"}</Button>
                    ) : (
                      <Button disabled={busy === "start"} onClick={() => runAction("start", "/api/miner/start")}><PlayIcon data-icon="inline-start" />{busy === "start" ? "Starting" : "Start miner"}</Button>
                    )}
                    <Button variant="outline" disabled={!state.miner.running || busy === "reload"} onClick={() => runAction("reload", "/api/miner/reload")}><ArrowsClockwiseIcon data-icon="inline-start" />Reload inventory</Button>
                  </div>
                </div>
                <div className="order-1 min-h-60 bg-muted lg:order-2 lg:min-h-full">
                  {current.category_image_url ? <img className="h-full max-h-[300px] w-full object-cover object-top" src={current.category_image_url} alt={`${current.game || "Current game"} category art`} /> : <div className="flex h-full min-h-60 items-center justify-center text-muted-foreground"><GameControllerIcon className="size-14" /></div>}
                </div>
              </section>

              {state.miner.running && state.login.user_id === "-" && (
                <section className="rounded-2xl border border-orange-500/25 bg-orange-500/8 p-5 sm:flex sm:items-center sm:justify-between sm:gap-6">
                  <div>
                    <p className="font-semibold">Connect Twitch</p>
                    {state.login.user_code ? (
                      <p className="mt-1 text-sm text-muted-foreground">Open Twitch on any device and enter <strong className="select-all text-lg tracking-widest text-foreground">{state.login.user_code}</strong>. This server does not need a browser.</p>
                    ) : <p className="mt-1 text-sm text-muted-foreground">Use a device code for browser-free servers, or import a browser session.</p>}
                    <p className="mt-1 text-xs text-muted-foreground" role="status">{state.login.status}</p>
                  </div>
                  <div className="mt-4 flex shrink-0 flex-wrap gap-2 sm:mt-0">
                    {state.login.user_code && <a className="inline-flex h-9 items-center gap-2 rounded-lg border border-input bg-background px-3 text-sm font-medium" href={state.login.activation_url} rel="noreferrer" target="_blank">Activate on Twitch<LinkSimpleIcon /></a>}
                    <AndroidLoginDialog busy={busy === "android-login"} loginUrl={state.android_login_url || ""} onImport={importTwitchRedirect} />
                    {state.login_method !== "device" && <DeviceLoginDialog busy={!!busy} onConfirm={deviceLogin} />}
                    <ImportTokenDialog busy={busy === "import-token"} onImport={importTwitch} />
                  </div>
                </section>
              )}

              <section className="grid grid-cols-2 gap-4 sm:grid-cols-4">
                <Metric label="Active campaigns" value={active} icon={<GiftIcon />} />
                <Metric label="Online channels" value={online} icon={<UsersIcon />} />
                <Metric label="Websocket topics" value={state.websockets.reduce((sum, socket) => sum + socket.topics, 0)} icon={<WifiHighIcon />} />
                <Metric label="Miner state" value={state.miner.running ? "Online" : "Stopped"} icon={<PowerIcon />} />
              </section>

              <section className="grid overflow-hidden rounded-2xl border border-border bg-card sm:grid-cols-2 lg:grid-cols-4">
                <StatusCell label="Watching" value={watching ? `@${watching.name}` : "Idle"} detail={watching ? (watchedIsPriority ? "Priority streamer" : "Drop channel") : "Waiting for work"} />
                <StatusCell label="Predictions" value={betting} detail={watchingPoints?.status || "No active prediction"} />
                <StatusCell label="Channel points" value={watchingPoints?.balance != null ? watchingPoints.balance.toLocaleString() : "—"} detail={lastPointClaim ? "Bonus claimed" : watchingPoints ? "Monitoring" : "Not monitored"} />
                <StatusCell label="Campaign discovery" value={campaignSource} detail={state.campaign_source === "third_party" ? "Twitch inventory stays authoritative" : "Direct from Twitch"} />
              </section>

              <section className="grid gap-5 lg:grid-cols-[minmax(0,1.3fr)_minmax(280px,.7fr)]">
                <div className="rounded-2xl border border-border bg-card p-5">
                  <div className="mb-4 flex items-center justify-between gap-4"><div><h2 className="text-lg font-semibold tracking-tight">Current progress</h2><p className="mt-1 text-sm text-muted-foreground">{current.rewards || "No reward selected yet"}</p></div><span className="text-sm tabular-nums text-muted-foreground">{current.remaining || "--:--:--"}</span></div>
                  <div className="space-y-3">
                    <Progress value={(current.drop_progress || 0) * 100}><ProgressLabel>Drop</ProgressLabel><span className="ml-auto text-sm tabular-nums text-muted-foreground">{percent(current.drop_progress)}</span></Progress>
                    <Progress value={(current.campaign_progress || 0) * 100}><ProgressLabel>Campaign</ProgressLabel><span className="ml-auto text-sm tabular-nums text-muted-foreground">{percent(current.campaign_progress)}</span></Progress>
                  </div>
                  {current.benefits && current.benefits.length > 0 && <div className="scrollbar-theme mt-4 flex gap-3 overflow-x-auto pb-2">{current.benefits.map((benefit) => <div key={`${benefit.name}-${benefit.image_url}`} className="flex min-w-40 items-center gap-3 rounded-xl bg-muted p-2.5"><img className="size-12 rounded-lg object-cover" src={benefit.image_url} alt={benefit.name} /><span className="line-clamp-2 text-xs font-medium">{benefit.name}</span></div>)}</div>}
                </div>
                <div className="rounded-2xl border border-border bg-card p-5">
                  <h2 className="text-lg font-semibold tracking-tight">Watching now</h2>
                  {watching ? <div className="mt-6"><div className="flex size-11 items-center justify-center rounded-xl bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"><BroadcastIcon className="size-5" /></div><p className="mt-4 font-semibold">{watching.name}</p><p className="mt-1 text-sm text-muted-foreground">{watching.game || "Twitch stream"}</p><div className="mt-5 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground"><span>{watching.viewers || "0"} viewers</span>{watchingPoints?.balance != null && <span>{watchingPoints.balance.toLocaleString()} channel points</span>}</div>{lastPointClaim && <p className="mt-3 line-clamp-2 text-xs text-emerald-600 dark:text-emerald-400">{lastPointClaim.replace(/^\d\d:\d\d:\d\d:\s*/, "")}</p>}</div> : <div className="mt-8 text-sm leading-relaxed text-muted-foreground">The miner will choose an eligible live channel when a campaign is ready.</div>}
                </div>
              </section>
            </motion.div>
          )}
        </TabsContent>

        <TabsContent value="campaigns" className="min-h-0 overflow-hidden pt-5"><Campaigns campaigns={state.campaigns} /></TabsContent>
        <TabsContent value="channels" className="min-h-0 overflow-hidden pt-5"><Channels state={state} busy={busy} onSelect={(id) => runAction("channel", "/api/channels/select", { method: "POST", body: JSON.stringify({ channel_id: id }) })} /></TabsContent>
        <TabsContent value="games" className="min-h-0 overflow-hidden pt-5"><GameRules draft={settingsDraft} dirty={settingsDirty} busy={busy} onChange={changeSetting} onSave={saveSettings} /></TabsContent>
        <TabsContent value="predictions" className="min-h-0 overflow-hidden pt-5"><Predictions predictions={state.predictions} draft={settingsDraft} dirty={settingsDirty} busy={busy} onChange={changeSetting} onSave={saveSettings} /></TabsContent>
        <TabsContent value="settings" className="min-h-0 overflow-hidden pt-5"><SettingsPanel draft={settingsDraft} dirty={settingsDirty} busy={busy} session={session} notifications={state.notifications} notificationDraft={notificationDraft} notificationDirty={notificationDirty} notificationMessage={notificationMessage} loginUrl={state.android_login_url || ""} onSignedOut={onSignedOut} onChange={changeSetting} onNotificationChange={changeNotification} onSave={saveSettings} onSaveNotifications={saveNotifications} onTestNotifications={testNotifications} onRemoveNotifications={removeNotifications} onInvalidate={resetTwitch} onImport={importTwitch} onImportRedirect={importTwitchRedirect} onDeviceLogin={deviceLogin} /></TabsContent>
        <TabsContent value="logs" className="min-h-0 overflow-hidden pt-5"><Logs logs={state.logs} /></TabsContent>
      </Tabs>

      <AnimatePresence>{pointNotice && <motion.div role="status" aria-live="polite" initial={reduce ? false : { opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: 8 }} className="fixed bottom-16 right-4 z-50 max-w-sm rounded-xl border border-emerald-500/25 bg-card px-4 py-3 text-sm text-foreground shadow-lg"><span className="mr-2 text-emerald-500">●</span>{pointNotice}</motion.div>}</AnimatePresence>

      <footer className="shrink-0 border-t border-border bg-background">
        <div className="mx-auto flex max-w-[1500px] flex-col gap-2 px-4 py-3 text-xs text-muted-foreground sm:flex-row sm:items-center sm:justify-between sm:px-6">
          <span>DropForge {session.version.replaceAll("_", " ")}. Self-hosted Twitch drops miner.</span>
          <div className="flex flex-wrap gap-4"><a className="hover:text-foreground" href="https://www.twitch.tv/drops/inventory" rel="noreferrer" target="_blank">Twitch inventory</a><a className="hover:text-foreground" href="https://www.twitch.tv/drops/campaigns" rel="noreferrer" target="_blank">All campaigns</a><a className="flex items-center gap-1 hover:text-foreground" href="https://github.com/HimanM" rel="noreferrer" target="_blank"><GithubLogoIcon /> HimanM</a></div>
        </div>
      </footer>
    </main>
  )
}

function OverviewSkeleton() {
  return <div className="space-y-7"><Skeleton className="h-[420px] rounded-2xl" /><div className="grid grid-cols-2 gap-5 sm:grid-cols-4">{Array.from({ length: 4 }, (_, index) => <Skeleton key={index} className="h-16" />)}</div><div className="grid gap-5 lg:grid-cols-2"><Skeleton className="h-64 rounded-2xl" /><Skeleton className="h-64 rounded-2xl" /></div></div>
}

function StatusCell({ label, value, detail }: { label: string; value: string; detail: string }) {
  return <div className="min-w-0 border-b border-border p-4 last:border-b-0 sm:[&:nth-last-child(-n+2)]:border-b-0 sm:[&:nth-child(odd)]:border-r lg:border-b-0 lg:border-r lg:last:border-r-0"><p className="text-xs text-muted-foreground">{label}</p><p className="mt-1 truncate font-semibold">{value}</p><p className="mt-1 truncate text-xs text-muted-foreground">{detail}</p></div>
}

function PageFrame({ title, description, actions, navigation, children }: { title: string; description: string; actions?: ReactNode; navigation?: ReactNode; children: ReactNode }) {
  return <section className="flex h-full min-h-0 flex-col">
    <div className="flex shrink-0 flex-col gap-4 pb-5 sm:flex-row sm:items-end sm:justify-between">
      <div><h1 className="text-2xl font-semibold tracking-[-0.03em]">{title}</h1><p className="mt-1 text-sm text-muted-foreground">{description}</p></div>
      {actions}
    </div>
    {navigation}
    <div className="scrollbar-theme min-h-0 flex-1 overflow-y-auto overscroll-contain pb-6 pr-1">{children}</div>
  </section>
}

function Campaigns({ campaigns }: { campaigns: Campaign[] }) {
  const [query, setQuery] = useState("")
  const [filter, setFilter] = useState<CampaignFilter>("available")
  const [rewards, setRewards] = useState<RewardFilter>("all")
  const visible = useMemo(() => filterCampaigns(campaigns, filter, rewards, query), [campaigns, filter, rewards, query])

  const controls = <div className="flex flex-wrap gap-2"><div className="relative min-w-0 flex-1 basis-full sm:basis-auto"><MagnifyingGlassIcon className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" /><Input aria-label="Search campaigns" className="h-9 min-w-0 pl-9 sm:w-56" placeholder="Search campaigns" value={query} onChange={(event) => setQuery(event.target.value)} /></div><select aria-label="Reward type" className="h-9 flex-1 rounded-lg border border-input bg-background px-2 text-sm sm:flex-none" value={rewards} onChange={(event) => setRewards(event.target.value as RewardFilter)}><option value="all">Drops &amp; badges</option><option value="free-badges">Free badges</option></select><select aria-label="Campaign status" className="h-9 flex-1 rounded-lg border border-input bg-background px-2 text-sm sm:flex-none" value={filter} onChange={(event) => setFilter(event.target.value as CampaignFilter)}><option value="available">Available</option><option value="all">All</option><option value="finished">Finished</option></select></div>

  return <PageFrame title="Campaigns" description={rewards === "free-badges" ? "Free watch-time badges across categories. Mining priorities are unchanged." : "Category art, rewards, eligibility, and progress from Twitch."} actions={controls}>
    {visible.length === 0 ? <div className="rounded-2xl border border-dashed border-border p-12 text-center"><GiftIcon className="mx-auto size-8 text-muted-foreground" /><p className="mt-4 font-medium">No campaigns match</p><p className="mt-1 text-sm text-muted-foreground">Try another filter or reload the inventory.</p></div> : <div className="grid gap-5 xl:grid-cols-2">{visible.map((campaign) => <CampaignCard key={campaign.id} campaign={campaign} />)}</div>}
  </PageFrame>
}

function CampaignCard({ campaign }: { campaign: Campaign }) {
  const badgesOnly = campaign.drops.every((drop) => drop.is_free_badge)
  return <article className="grid overflow-hidden rounded-2xl border border-border bg-card sm:grid-cols-[150px_minmax(0,1fr)]">
    <img className="h-52 w-full object-cover object-top sm:h-full" src={campaign.category_image_url} alt={`${campaign.game} category art`} loading="lazy" />
    <div className="min-w-0 p-4 sm:p-5">
      <div className="flex items-start justify-between gap-4"><div className="min-w-0"><p className="line-clamp-2 text-sm font-semibold">{campaign.categories?.join(", ") || campaign.game}</p><h2 className="mt-1 line-clamp-2 text-base leading-snug text-muted-foreground">{campaign.name}</h2></div><Badge variant="secondary" className={statusTone(campaign.status)}>{campaign.status}</Badge></div>
      <div className="mt-4 flex flex-wrap gap-x-4 gap-y-2 text-xs text-muted-foreground"><span className="flex items-center gap-1.5"><ClockIcon />Ends {new Date(campaign.ends).toLocaleDateString()}</span>{badgesOnly ? <span className="text-primary">Free watch-time badges</span> : <span className={campaign.linked || campaign.eligible ? "text-emerald-600 dark:text-emerald-400" : "text-amber-600 dark:text-amber-400"}>{campaign.linked ? "Account linked" : campaign.eligible ? "Farming without link" : "Link required"}</span>}</div>
      <Progress className="mt-5" value={campaign.progress * 100}><ProgressLabel>Progress</ProgressLabel><span className="ml-auto text-sm tabular-nums text-muted-foreground">{percent(campaign.progress)}</span></Progress>
      <div className="scrollbar-theme mt-5 flex gap-2 overflow-x-auto pb-2">{campaign.drops.flatMap((drop) => drop.benefits.map((benefit) => <div key={`${drop.id}-${benefit.id || benefit.name}`} className="w-28 shrink-0 rounded-xl bg-muted p-2"><img className="aspect-square w-full rounded-lg object-contain" src={benefit.image_url} alt={benefit.name} loading="lazy" /><p className="mt-2 line-clamp-2 text-[11px] font-medium leading-snug">{benefit.name}</p><p className="mt-1 text-[10px] text-muted-foreground">{rewardProgress(drop, campaign)}</p></div>))}</div>
      {!badgesOnly && !campaign.linked && campaign.link_url && <a className="mt-4 inline-flex items-center gap-1.5 text-xs font-medium text-primary hover:underline" href={campaign.link_url} rel="noreferrer" target="_blank">Link to receive rewards<LinkSimpleIcon /></a>}
    </div>
  </article>
}

function rewardProgress(drop: Drop, campaign: Campaign) {
  if (drop.repeat_times && drop.repeat_times > 1) {
    if (drop.claimed || drop.earned) return "Reward earned"
    if (drop.next_period_at) return `${drop.periods_done || 0}/${drop.repeat_times} days · next window pending`
    const day = Math.min((drop.periods_done || 0) + 1, drop.repeat_times)
    return `Day ${day}/${drop.repeat_times} · ${drop.current_minutes}/${drop.required_minutes} min`
  }
  return drop.is_free_badge && (drop.claimed || drop.earned) ? "Badge earned" : drop.claim_pending ? campaign.linked ? "Claim pending confirmation" : "Earned · link to receive" : drop.claimed ? "Claimed" : drop.earned ? campaign.linked ? "Earned · awaiting claim" : "Earned · link to receive" : `${drop.current_minutes}/${drop.required_minutes} min`
}

function Channels({ state, busy, onSelect }: { state: MinerState; busy: string; onSelect: (id: string) => void }) {
  return <PageFrame title="Channels" description="Inspect candidates and switch the active stream.">{state.channels.length === 0 ? <div className="rounded-2xl border border-dashed border-border p-12 text-center text-sm text-muted-foreground">Channels appear after inventory discovery.</div> : <div className="grid gap-3 lg:grid-cols-2">{state.channels.map((channel) => <div key={channel.iid} className={cn("grid min-w-0 grid-cols-[auto_minmax(0,1fr)] items-center gap-x-4 gap-y-3 rounded-2xl border bg-card p-4 sm:grid-cols-[auto_minmax(0,1fr)_auto]", channel.watching ? "border-emerald-500/35" : "border-border")}><div className={cn("flex size-11 shrink-0 items-center justify-center rounded-xl bg-muted", channel.watching && "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400")}><BroadcastIcon className="size-5" /></div><div className="min-w-0"><div className="flex min-w-0 items-center gap-2"><p className="truncate font-semibold">{channel.name}</p>{channel.watching && <Badge className="shrink-0" variant="secondary">Watching</Badge>}</div><p className="mt-1 truncate text-xs text-muted-foreground">{channel.game || "No category"} · {channel.viewers || "0"} viewers · {channel.eligible ? "Earnable drop" : channel.drops ? "Drops tag only" : "No drop"}</p></div><Button className="col-span-2 w-full sm:col-span-1 sm:w-auto" size="sm" variant="outline" disabled={channel.watching || busy === "channel" || !state.miner.running} onClick={() => onSelect(channel.iid)}>Watch</Button></div>)}</div>}</PageFrame>
}

function GameRules({ draft, dirty, busy, onChange, onSave }: { draft: Partial<Settings>; dirty: boolean; busy: string; onChange: SettingsChange; onSave: (reload: boolean) => void }) {
  const [streamer, setStreamer] = useState("")
  const add = (key: "priority" | "exclude", game: string) => { if (!draft[key]?.includes(game)) onChange(key, [...(draft[key] || []), game]) }
  const remove = (key: "priority" | "exclude", game: string) => onChange(key, (draft[key] || []).filter((item) => item !== game))
  const move = (game: string, offset: number) => { const list = [...(draft.priority || [])]; const index = list.indexOf(game); const next = Math.max(0, Math.min(list.length - 1, index + offset)); if (index === next) return; list.splice(index, 1); list.splice(next, 0, game); onChange("priority", list) }
  const moveStreamer = (login: string, offset: number) => { const list = [...(draft.streamers || [])]; const index = list.indexOf(login); const next = Math.max(0, Math.min(list.length - 1, index + offset)); if (index === next) return; list.splice(index, 1); list.splice(next, 0, login); onChange("streamers", list) }
  const addStreamer = (event: FormEvent) => { event.preventDefault(); const login = streamer.trim().replace(/^@/, ""); if (login && !draft.streamers?.includes(login)) onChange("streamers", [...(draft.streamers || []), login]); setStreamer("") }

  return <PageFrame title="Game rules" description="Choose priority order and games the miner should ignore." actions={<SaveActions dirty={dirty} busy={busy} onSave={onSave} />}>
    <div className="grid gap-5 xl:grid-cols-2">
      <SettingsGroup title="Priority games" icon={<GameControllerIcon />}>
        <div className="flex items-center justify-between gap-4"><p className="text-sm text-muted-foreground">The miner checks these games in order.</p><GamePicker title="Add priority games" available={draft.available_games || []} selected={draft.priority || []} onAdd={(game) => add("priority", game)} /></div>
        <OrderedList items={draft.priority || []} empty="No priority games added." onRemove={(game) => remove("priority", game)} onMove={move} />
      </SettingsGroup>
      <SettingsGroup title="Excluded games" icon={<TrashIcon />}>
        <div className="flex items-center justify-between gap-4"><p className="text-sm text-muted-foreground">Campaigns for these games are skipped.</p><GamePicker title="Exclude games" available={draft.available_games || []} selected={draft.exclude || []} onAdd={(game) => add("exclude", game)} /></div>
        <OrderedList items={draft.exclude || []} empty="No excluded games added." onRemove={(game) => remove("exclude", game)} />
      </SettingsGroup>
      <div className="xl:col-span-2"><SettingsGroup title="Priority streamers" icon={<UsersIcon />}>
        <p className="text-sm text-muted-foreground">Preferred channels win ties within a drop category. When no drops or badges are farmable, the miner watches the first online channel in this list.</p>
        <form className="flex flex-col gap-2 sm:flex-row" onSubmit={addStreamer}><Input aria-label="Twitch streamer" placeholder="example_streamer or Twitch URL" value={streamer} onChange={(event) => setStreamer(event.target.value)} /><Button type="submit" variant="outline" disabled={!streamer.trim()}><PlusIcon />Add streamer</Button></form>
        <OrderedList items={draft.streamers || []} empty="No priority streamers added." onRemove={(login) => onChange("streamers", (draft.streamers || []).filter((item) => item !== login))} onMove={moveStreamer} prefix="@" />
      </SettingsGroup></div>
    </div>
  </PageFrame>
}

function GamePicker({ title, available, selected, onAdd }: { title: string; available: string[]; selected: string[]; onAdd: (game: string) => void }) {
  const [query, setQuery] = useState("")
  const visible = useMemo(() => Array.from(new Set(available)).filter((game) => game.toLowerCase().includes(query.toLowerCase())), [available, query])

  return <Dialog>
    <DialogTrigger render={<Button variant="outline" />}><PlusIcon />Add game</DialogTrigger>
    <DialogContent className="inset-y-0 right-0 left-auto top-0 h-[100dvh] max-h-none w-full max-w-md translate-x-0 translate-y-0 grid-rows-[auto_auto_minmax(0,1fr)_auto] gap-0 rounded-none border-l border-border p-0 data-open:slide-in-from-right-4 data-closed:slide-out-to-right-4 sm:rounded-l-2xl">
      <DialogHeader className="border-b border-border px-5 py-5"><DialogTitle>{title}</DialogTitle><DialogDescription>Search the Twitch inventory and add one or more games.</DialogDescription></DialogHeader>
      <div className="border-b border-border p-4"><div className="relative"><MagnifyingGlassIcon className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" /><Input className="pl-9" autoFocus placeholder="Search games" value={query} onChange={(event) => setQuery(event.target.value)} /></div></div>
      <div className="scrollbar-theme min-h-0 overflow-y-auto p-3">
        {visible.length === 0 ? <div className="p-8 text-center text-sm text-muted-foreground">No games match your search.</div> : <div className="grid gap-1">{visible.map((game) => { const chosen = selected.includes(game); return <button type="button" key={game} disabled={chosen} onClick={() => onAdd(game)} className="flex min-h-11 w-full items-center justify-between gap-4 rounded-xl px-3 py-2 text-left text-sm font-medium transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60"><span className="min-w-0 truncate">{game}</span>{chosen ? <CheckCircleIcon className="shrink-0 text-primary" /> : <PlusIcon className="shrink-0 text-muted-foreground" />}</button> })}</div>}
      </div>
      <div className="border-t border-border px-5 py-3 text-xs text-muted-foreground">{selected.length} selected</div>
    </DialogContent>
  </Dialog>
}

function Predictions({ predictions, draft, dirty, busy, onChange, onSave }: { predictions: Prediction[]; draft: Partial<Settings>; dirty: boolean; busy: string; onChange: SettingsChange; onSave: (reload: boolean) => void }) {
  const settings = draft.predictions || DEFAULT_PREDICTIONS
  const request = predictions[0]
  const change = <K extends keyof PredictionSettings>(key: K, value: PredictionSettings[K]) => onChange("predictions", { ...settings, [key]: value })
  return <PageFrame title="Predictions" description="Monitor priority streamers and optionally place risk-sized underdog predictions." actions={<SaveActions dirty={dirty} busy={busy} onSave={onSave} />}>
    <div className="space-y-5">
      <div className="space-y-4">
        {request && <PredictionRoute prediction={request} />}
        {predictions.length === 0 ? <div className="rounded-2xl border border-dashed border-border p-12 text-center"><ChartLineUpIcon className="mx-auto size-8 text-muted-foreground" /><p className="mt-4 font-medium">No priority streamers are being monitored</p><p className="mt-1 text-sm text-muted-foreground">Add channels under Game rules. Prediction monitoring does not require idle watching.</p></div> : predictions.map((prediction) => <PredictionCard key={prediction.channel_id} prediction={prediction} />)}
      </div>
      <div className="grid items-stretch gap-5 lg:grid-cols-2 xl:grid-cols-3">
        <SettingsGroup title="Automation" icon={<ChartLineUpIcon />}>
          <Toggle label="Watch priority streamers while idle" description="Only controls idle viewing. Drop and badge farming always keep their normal priority." checked={Boolean(draft.idle_streamer_watch)} onChange={(value) => onChange("idle_streamer_watch", value)} />
          <Separator />
          <Toggle label="Automatic betting" description="Allow DropForge to submit a prediction when the conservative edge and liquidity checks pass." checked={settings.auto_bet} onChange={(value) => change("auto_bet", value)} />
          <Toggle label="Always bet an underdog" description="If no outcome reaches the edge target, use the most defensible underdog and a small risk-sized stake. Liquidity, reserve, cap, terms, and region checks still apply." checked={settings.always_bet_underdog} onChange={(value) => change("always_bet_underdog", value)} />
          <Toggle label="Dry run" description="Calculate and log a suggested stake without spending channel points." checked={settings.dry_run} onChange={(value) => change("dry_run", value)} />
          <p className="mt-auto rounded-xl border border-amber-500/25 bg-amber-500/8 p-3 text-xs leading-relaxed text-muted-foreground">Predictions use Twitch channel points and can lose. Leave dry run on until the observed suggestions match your risk tolerance.</p>
        </SettingsGroup>
        <SettingsGroup title="Stake limits" icon={<CoinsIcon />}>
          <PredictionRisk value={settings.risk_level} onChange={(value) => change("risk_level", value)} />
          <PredictionNumber label="Minimum bet" description="Use -1 for automatic sizing. A fixed minimum is never forced when the conservative stake is lower." value={settings.min_stake} min={-1} max={250000} onChange={(value) => change("min_stake", value)} />
          <PredictionNumber label="Maximum bet" description="Hard cap per prediction." value={settings.max_stake} min={10} max={250000} onChange={(value) => change("max_stake", value)} />
          <PredictionNumber label="Balance reserve" description="Points the engine must leave untouched." value={settings.reserve} min={0} max={10000000} onChange={(value) => change("reserve", value)} />
        </SettingsGroup>
        <SettingsGroup title="Decision rules" icon={<ListChecksIcon />}>
          <PredictionNumber label="Minimum participants" description="Set 1 to place only the minimum stake on an empty outcome when exactly one viewer has predicted." value={settings.min_users} min={1} max={1000000} onChange={(value) => change("min_users", value)} />
          <PredictionNumber label="Minimum point pool" description="Ignore thin markets." value={settings.min_pool} min={0} max={1000000000} onChange={(value) => change("min_pool", value)} />
          <PredictionNumber label="Minimum conservative edge (%)" description="Required lower-bound edge over the current point pool." value={settings.edge_percent} min={0} max={100} step={0.5} onChange={(value) => change("edge_percent", value)} />
          <PredictionNumber label="Short prediction threshold (seconds)" description="Predictions at or below this length are evaluated near closing." value={settings.short_window_seconds} min={60} max={1800} onChange={(value) => change("short_window_seconds", value)} />
          <PredictionNumber label="Short prediction lead (seconds)" description="Evaluate this many seconds before the timer closes." value={settings.short_lead_seconds} min={1} max={30} onChange={(value) => change("short_lead_seconds", value)} />
          <PredictionNumber label="Long prediction observation time (seconds)" description="Minimum time to collect pool data after a long prediction opens." value={settings.long_delay_seconds} min={10} max={1800} onChange={(value) => change("long_delay_seconds", value)} />
          <PredictionNumber label="Long prediction remaining time (seconds)" description="Set 0 to bet after the observation time. Otherwise, wait until this many seconds remain before betting." value={settings.long_lead_seconds} min={0} max={1800} onChange={(value) => change("long_lead_seconds", value)} />
        </SettingsGroup>
      </div>
    </div>
  </PageFrame>
}

const RISK_LEVELS = [
  { label: "Conservative", detail: "Quarter Kelly · fallback capped at 1%" },
  { label: "Balanced", detail: "Half Kelly · fallback capped at 2.5%" },
  { label: "Adventurous", detail: "Full Kelly · fallback capped at 5%" },
]

function PredictionRoute({ prediction }: { prediction: Prediction }) {
  const [showIp, setShowIp] = useState(false)
  const status = prediction.betting_availability || "UNKNOWN"
  if (!prediction.request_location && !prediction.request_ip && status === "UNKNOWN") return null
  const message = status === "AVAILABLE" ? "Point bets expected available" : status === "RESTRICTED" ? "Point bets unavailable" : status === "CONDITIONAL" ? "Availability depends on stream category" : "Availability not verified"
  const tone = status === "AVAILABLE" ? "text-emerald-700 dark:text-emerald-400" : status === "RESTRICTED" ? "text-destructive" : status === "CONDITIONAL" ? "text-amber-700 dark:text-amber-300" : "text-muted-foreground"
  return <p className="text-xs text-muted-foreground">Twitch route: <span className="font-medium text-foreground">{prediction.request_location || "IP hidden"}</span>{prediction.request_ip && <>{showIp && <span className="ml-1 font-mono">({prediction.request_ip})</span>}<button type="button" className="ml-1 font-medium text-primary hover:underline" aria-expanded={showIp} onClick={() => setShowIp((visible) => !visible)}>{showIp ? "Hide IP" : "Show IP"}</button></>}<span className="mx-2">·</span><span className={cn("font-medium", tone)}>{message}</span></p>
}

function PredictionRisk({ value, onChange }: { value: number; onChange: (value: number) => void }) {
  const selected = RISK_LEVELS[value] || RISK_LEVELS[0]
  return <Field label="Risk tolerance" description={`${selected.label}: ${selected.detail}`}>
    <input className="h-6 w-full cursor-pointer accent-primary" type="range" min={0} max={2} step={1} value={value} aria-label="Prediction risk tolerance" onChange={(event) => onChange(Number(event.target.value))} />
    <div className="flex justify-between text-[11px] text-muted-foreground">{RISK_LEVELS.map((level, index) => <span key={level.label} className={cn(index === value && "font-semibold text-foreground")}>{level.label}</span>)}</div>
  </Field>
}

function PredictionNumber({ label, description, value, min, max, step = 1, onChange }: { label: string; description: string; value: number; min: number; max: number; step?: number; onChange: (value: number) => void }) {
  return <Field label={label} description={description}><Input type="number" inputMode="numeric" value={value} min={min} max={max} step={step} onChange={(event) => onChange(Number(event.target.value))} /></Field>
}

function PredictionCard({ prediction }: { prediction: Prediction }) {
  const totalPoints = prediction.outcomes.reduce((sum, outcome) => sum + outcome.points, 0)
  const totalUsers = prediction.outcomes.reduce((sum, outcome) => sum + outcome.users, 0)
  const scheduled = prediction.scheduled_at ? Math.max(0, Math.ceil((new Date(prediction.scheduled_at).getTime() - Date.now()) / 1000)) : null
  const closes = prediction.closes_at ? Math.max(0, Math.ceil((new Date(prediction.closes_at).getTime() - Date.now()) / 1000)) : null
  const plannedStake = prediction.stake || prediction.suggested_stake
  const plannedOutcome = prediction.picked_outcome_id || prediction.suggested_outcome_id
  const plannedTitle = prediction.picked_outcome_id
    ? prediction.outcomes.find((outcome) => outcome.id === prediction.picked_outcome_id)?.title
    : prediction.suggested_outcome_title
  return <article className="rounded-2xl border border-border bg-card p-5">
    <div className="flex flex-wrap items-start justify-between gap-3"><div><p className="text-xs text-muted-foreground">@{prediction.channel}</p><h2 className="mt-1 text-lg font-semibold tracking-tight">{prediction.title || "Waiting for a prediction"}</h2></div><div className="flex items-center gap-2"><Badge variant="secondary" className={statusTone(prediction.status)}>{prediction.status}</Badge><Badge variant="secondary">{prediction.balance == null ? "—" : prediction.balance.toLocaleString()} pts</Badge></div></div>
    {prediction.tos_accepted === false && <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/30 bg-amber-500/8 px-4 py-3 text-sm text-amber-800 dark:text-amber-300"><span>Automatic betting is blocked until this account accepts Twitch's Prediction Terms.</span><a className="font-medium underline underline-offset-4" href={`https://www.twitch.tv/${prediction.channel}`} target="_blank" rel="noreferrer">Open Twitch</a></div>}
    <div className="mt-5 grid overflow-hidden rounded-xl bg-muted/60 sm:grid-cols-2 lg:grid-cols-4 lg:divide-x lg:divide-border">
      <PredictionFact label="Balance" value={prediction.balance == null ? "—" : `${prediction.balance.toLocaleString()} pts`} />
      <PredictionFact label={prediction.stake ? "Submitted bet" : "Planned bet"} value={plannedStake ? `${plannedStake.toLocaleString()} pts` : "No bet yet"} detail={plannedTitle || undefined} />
      <PredictionFact label="Timing" value={prediction.status === "ACTIVE" && scheduled !== null ? `Bet in ${duration(scheduled)}` : prediction.status.toLowerCase()} detail={prediction.status === "ACTIVE" && closes !== null ? `Closes in ${duration(closes)}` : undefined} />
      <PredictionFact label="Result" value={prediction.result || "Pending"} detail={prediction.points_won != null ? `${prediction.points_won.toLocaleString()} points returned` : undefined} />
    </div>
    {prediction.outcomes.length > 0 && <div className="mt-5 grid gap-3 sm:grid-cols-2">{prediction.outcomes.map((outcome) => { const share = totalPoints ? outcome.points / totalPoints : 0; const users = totalUsers ? outcome.users / totalUsers : 0; const selected = plannedOutcome === outcome.id; const submitted = prediction.picked_outcome_id === outcome.id; return <div key={outcome.id} className={cn("rounded-xl border border-border bg-muted/50 p-4", selected && "border-primary/50 bg-primary/5")}><div className="flex items-center justify-between gap-3"><p className="truncate text-sm font-semibold">{outcome.title}</p>{selected && <Badge>{submitted ? "Bet" : "Plan"} · {plannedStake.toLocaleString()}</Badge>}</div><div className="mt-3 h-1.5 overflow-hidden rounded-full bg-background"><div className="h-full rounded-full bg-primary" style={{ width: `${share * 100}%` }} /></div><div className="mt-2 flex justify-between text-xs tabular-nums text-muted-foreground"><span>{outcome.points.toLocaleString()} pts · {(share * 100).toFixed(1)}%</span><span>{outcome.users.toLocaleString()} users · {(users * 100).toFixed(1)}%</span></div></div> })}</div>}
    <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-border pt-4 text-sm"><p className={prediction.last_error ? "text-destructive" : "text-muted-foreground"}>{prediction.last_error || prediction.decision}</p>{prediction.status === "ACTIVE" && scheduled !== null && <span className="shrink-0 text-xs tabular-nums text-muted-foreground">Decision in {duration(scheduled)}</span>}</div>
  </article>
}

function PredictionFact({ label, value, detail }: { label: string; value: string; detail?: string }) {
  return <div className="min-w-0 px-4 py-3"><p className="text-xs text-muted-foreground">{label}</p><p className="mt-1 truncate text-base font-semibold tabular-nums">{value}</p>{detail && <p className="mt-0.5 truncate text-xs text-muted-foreground">{detail}</p>}</div>
}

function duration(seconds: number) {
  if (seconds < 60) return `${seconds}s`
  return `${Math.floor(seconds / 60)}m ${seconds % 60}s`
}

function SaveActions({ dirty, busy, onSave }: { dirty: boolean; busy: string; onSave: (reload: boolean) => void }) {
  const saving = busy === "settings" || busy === "settings-reload"
  return <div className="flex flex-wrap gap-2"><Button variant="outline" disabled={!dirty || saving} onClick={() => onSave(false)}><FloppyDiskIcon />{busy === "settings" ? "Saving" : "Save"}</Button><Button disabled={saving} onClick={() => onSave(true)}><ArrowsClockwiseIcon />{busy === "settings-reload" ? "Saving and reloading" : "Save and reload"}</Button></div>
}

function SettingsPanel({ draft, dirty, busy, session, notifications, notificationDraft, notificationDirty, notificationMessage, loginUrl, onChange, onNotificationChange, onSave, onSaveNotifications, onTestNotifications, onRemoveNotifications, onInvalidate, onImport, onImportRedirect, onDeviceLogin, onSignedOut }: { draft: Partial<Settings>; dirty: boolean; busy: string; session: SessionMeta; notifications: Partial<NotificationSettings>; notificationDraft: NotificationDraft; notificationDirty: boolean; notificationMessage: string; loginUrl: string; onChange: SettingsChange; onNotificationChange: NotificationChange; onSave: (reload: boolean) => void; onSaveNotifications: () => void; onTestNotifications: () => void; onRemoveNotifications: () => void; onInvalidate: () => void; onImport: (token: string) => Promise<boolean>; onImportRedirect: (redirectUrl: string) => Promise<boolean>; onDeviceLogin: () => void; onSignedOut: () => void }) {
  const [section, setSection] = useState("mining")
  const priorityOnly = draft.priority_mode === PRIORITY_ONLY
  const setPriorityMode = (value: string) => { onChange("priority_mode", value); if (value !== PRIORITY_ONLY) onChange("farm_unlinked", false) }
  const sections = [
    { value: "mining", label: "Mining", icon: <ListChecksIcon /> },
    { value: "connection", label: "Connection", icon: <GlobeIcon /> },
    { value: "notifications", label: "Notifications", icon: <DiscordLogoIcon /> },
    { value: "security", label: "Security", icon: <KeyIcon /> },
  ]
  const navigation = <TabsList aria-label="Settings sections" variant="line" className="mb-6 grid min-h-12 w-full shrink-0 grid-cols-4 justify-start border-b border-border p-0 sm:flex">{sections.map((item) => <TabsTrigger key={item.value} value={item.value} className="min-h-12 flex-none gap-2 px-1 text-xs data-active:text-primary after:bottom-[-1px] after:bg-primary sm:px-5 sm:text-sm"><span className="hidden sm:inline-flex">{item.icon}</span>{item.label}</TabsTrigger>)}</TabsList>

  return <Tabs value={section} onValueChange={(value) => setSection(String(value))} className="flex h-full min-h-0 w-full flex-col gap-0">
    <PageFrame title="Settings" description="Manage your miner, notifications, and account access." navigation={navigation} actions={(section === "mining" || section === "connection" || dirty) ? <SaveActions dirty={dirty} busy={busy} onSave={onSave} /> : undefined}>
      <TabsContent value="mining">
      <SettingsGroup title="Mining behavior" icon={<ListChecksIcon />}>
        <Field label="Priority mode" description="Controls how eligible campaigns are ordered."><select className="h-9 w-full rounded-lg border border-input bg-background px-3 text-sm" value={draft.priority_mode || ""} onChange={(event) => setPriorityMode(event.target.value)}>{(draft.priority_modes || []).map((mode) => <option key={mode}>{mode}</option>)}</select></Field>
        <Toggle label="Farm unlinked drops" description={priorityOnly ? "Farm campaigns that do not require a linked game account." : "Available only when Priority mode is Priority list only."} checked={priorityOnly && Boolean(draft.farm_unlinked)} disabled={!priorityOnly} onChange={(value) => onChange("farm_unlinked", value)} />
        <Toggle label="Badge and emote drops" description="Include campaigns whose rewards are badges or emotes." checked={Boolean(draft.enable_badges_emotes)} onChange={(value) => onChange("enable_badges_emotes", value)} />
        <Toggle label="Auto-farm free badges" description="When priority work is idle, farm watch-time badge rewards. Subscription badges are skipped." checked={Boolean(draft.auto_farm_badges)} onChange={(value) => onChange("auto_farm_badges", value)} />
        <Toggle label="Skip drops that cannot finish" description="Skip a reward when its remaining watch time exceeds the time left before expiry. Continue with the next eligible reward or category." checked={Boolean(draft.skip_unfinishable_drops)} onChange={(value) => onChange("skip_unfinishable_drops", value)} />
        <Toggle label="Extra availability check" description="Run the additional Twitch availability lookup." checked={Boolean(draft.available_drops_check)} onChange={(value) => onChange("available_drops_check", value)} />
        <Toggle label="Trust allowed channels" description="Use a campaign's explicit channel list when Twitch's availability lookup omits it." checked={Boolean(draft.trust_allowed_channels)} onChange={(value) => onChange("trust_allowed_channels", value)} />
      </SettingsGroup>
      </TabsContent>
      <TabsContent value="connection">
      <SettingsGroup title="Connection" icon={<GlobeIcon />}>
        <Field label="Proxy URL" description="Optional HTTP or HTTPS proxy. Restart the miner after changing it."><Input value={draft.proxy || ""} placeholder="https://proxy.example:8080" onChange={(event) => onChange("proxy", event.target.value)} /></Field>
        <Field label="Language" description="Used for miner status messages after restart."><select className="h-9 w-full rounded-lg border border-input bg-background px-3 text-sm" value={draft.language || "English"} onChange={(event) => onChange("language", event.target.value)}>{(draft.languages || ["English"]).map((language) => <option key={language}>{language}</option>)}</select></Field>
        <Field label={`Connection quality: ${draft.connection_quality || 1}`} description="Higher values use longer network timeouts for slower connections."><input className="w-full accent-[var(--primary)]" type="range" min="1" max="6" value={draft.connection_quality || 1} onChange={(event) => onChange("connection_quality", Number(event.target.value))} /></Field>
      </SettingsGroup>
      </TabsContent>
      <TabsContent value="notifications">
      <SettingsGroup title="Discord notifications" icon={<DiscordLogoIcon />}>
        <div className="rounded-xl bg-muted p-4">
          <div className="flex items-center justify-between gap-4"><div><p className="text-sm font-medium">{notifications.webhook_label || "Not configured"}</p><p className="mt-1 text-xs leading-relaxed text-muted-foreground">The saved token stays on this server and is never returned to the browser.</p></div><Badge variant="secondary" className={notifications.configured ? "text-emerald-600 dark:text-emerald-400" : "text-muted-foreground"}>{notifications.configured ? "Configured" : "Not configured"}</Badge></div>
        </div>
        <Field label="Webhook URL" description="Paste an official Discord channel webhook. Saving a blank field keeps the existing URL."><Input type="password" autoComplete="off" value={notificationDraft.webhook_url} placeholder={notifications.configured ? "Saved webhook is hidden" : "https://discord.com/api/webhooks/..."} onChange={(event) => onNotificationChange("webhook_url", event.target.value)} /></Field>
        <Toggle label="Enable notifications" description="Drop events follow priorities, plus auto-farmed free badges. Auth and operational alerts are server-wide." checked={notificationDraft.enabled} onChange={(value) => onNotificationChange("enabled", value)} />
        <Toggle label="Earned Drops and badges" description="Notify when watch requirements finish, including auto-farmed free badges, delivery status, and reward art." checked={notificationDraft.notify_claimed} onChange={(value) => onNotificationChange("notify_claimed", value)} />
        <Toggle label="New priority Drops" description="Send one structured message when new rewards are detected." checked={notificationDraft.notify_new_drops} onChange={(value) => onNotificationChange("notify_new_drops", value)} />
        <Toggle label="Mining status" description="Report start, recovery, completion, and priority-channel problems." checked={notificationDraft.notify_status} onChange={(value) => onNotificationChange("notify_status", value)} />
        <Toggle label="Operational alerts" description="Optional global crash and Twitch verification alerts. These are not category-specific." checked={notificationDraft.notify_operational} onChange={(value) => onNotificationChange("notify_operational", value)} />
        <Toggle label="Twitch authentication alerts" description="Notify when login expires, verification fails, or authorization cannot connect. Includes recovery messages; retries are deduplicated." checked={notificationDraft.notify_auth} onChange={(value) => onNotificationChange("notify_auth", value)} />
        {notificationMessage && <p className="text-sm text-emerald-600 dark:text-emerald-400" role="status">{notificationMessage}</p>}
        <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap">
          <Button disabled={!notificationDirty || busy.startsWith("notifications")} onClick={onSaveNotifications}><FloppyDiskIcon />{busy === "notifications" ? "Saving" : "Save webhook"}</Button>
          <Button variant="outline" disabled={!notifications.configured || notificationDirty || busy.startsWith("notifications")} onClick={onTestNotifications}><PaperPlaneTiltIcon />{busy === "notifications-test" ? "Sending" : "Send test"}</Button>
          <Button variant="ghost" className="text-destructive hover:text-destructive" disabled={!notifications.configured || busy.startsWith("notifications")} onClick={onRemoveNotifications}><TrashIcon />{busy === "notifications-remove" ? "Removing" : "Remove"}</Button>
        </div>
      </SettingsGroup>
      </TabsContent>
      <TabsContent value="security">
      <SettingsGroup title="Security" icon={<KeyIcon />}>
        <div className="flex flex-col items-start justify-between gap-4 sm:flex-row"><div className="max-w-xl"><h3 className="text-sm font-medium">Administrator password</h3><p className="mt-1 text-sm leading-relaxed text-muted-foreground">Protect access to this dashboard. Changing the password signs out every website session without stopping the miner.</p></div><div className="shrink-0"><PasswordDialog session={session} onSignedOut={onSignedOut} /></div></div>
        <Separator />
        <div><h3 className="text-sm font-medium">Twitch authorization</h3><p className="mt-1 max-w-2xl text-sm leading-relaxed text-muted-foreground">Mobile login runs entirely in a browser on your phone or computer, then imports the final Twitch address. No browser runs on this server. Existing sessions survive updates.</p><div className="mt-4 flex flex-wrap gap-2"><AndroidLoginDialog busy={busy === "android-login"} loginUrl={loginUrl} onImport={onImportRedirect} /><DeviceLoginDialog busy={!!busy} onConfirm={onDeviceLogin} /><ImportTokenDialog busy={busy === "import-token"} onImport={onImport} /></div></div>
        <Separator />
        <div className="flex flex-col items-start justify-between gap-4 sm:flex-row"><div className="max-w-xl"><h3 className="text-sm font-medium">Reset Twitch session</h3><p className="mt-1 text-sm leading-relaxed text-muted-foreground">Remove the miner's saved authorization and sign in again. This does not log you out of Twitch in your browser.</p></div><div className="shrink-0"><ResetTwitchDialog busy={busy === "invalidate"} onConfirm={onInvalidate} /></div></div>
      </SettingsGroup>
      </TabsContent>
    </PageFrame>
  </Tabs>
}

function SettingsGroup({ title, icon, children }: { title: string; icon: ReactNode; children: ReactNode }) { return <div className="flex h-full flex-col rounded-2xl border border-border bg-card p-5"><div className="mb-5 flex items-center gap-2"><span className="text-primary">{icon}</span><h2 className="font-semibold">{title}</h2></div><div className="flex flex-1 flex-col gap-5">{children}</div></div> }
function Field({ label, description, children }: { label: string; description: string; children: ReactNode }) { return <div className="space-y-2"><div><p className="text-sm font-medium">{label}</p><p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">{description}</p></div>{children}</div> }
function Toggle({ label, description, checked, disabled = false, onChange }: { label: string; description: string; checked: boolean; disabled?: boolean; onChange: (value: boolean) => void }) { return <div className={cn("flex items-center justify-between gap-5", disabled && "opacity-60")}><div><p className="text-sm font-medium">{label}</p><p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">{description}</p></div><Switch checked={checked} disabled={disabled} onCheckedChange={onChange} aria-label={label} /></div> }
function OrderedList({ items, empty, prefix = "", onRemove, onMove }: { items: string[]; empty: string; prefix?: string; onRemove: (item: string) => void; onMove?: (item: string, offset: number) => void }) { return items.length === 0 ? <p className="text-sm text-muted-foreground">{empty}</p> : <div className="space-y-2">{items.map((item, index) => <div className="flex items-center gap-2 rounded-xl bg-muted px-3 py-2" key={item}><span className="min-w-0 flex-1 truncate text-sm">{prefix}{item}</span>{onMove && <><Button size="icon-xs" variant="ghost" aria-label={`Move ${item} up`} disabled={index === 0} onClick={() => onMove(item, -1)}><CaretUpIcon /></Button><Button size="icon-xs" variant="ghost" aria-label={`Move ${item} down`} disabled={index === items.length - 1} onClick={() => onMove(item, 1)}><CaretDownIcon /></Button></>}<Button size="icon-xs" variant="ghost" aria-label={`Remove ${item}`} onClick={() => onRemove(item)}><TrashIcon /></Button></div>)}</div> }

function PasswordDialog({ session, onSignedOut }: { session: SessionMeta; onSignedOut: () => void }) {
  const [current, setCurrent] = useState("")
  const [next, setNext] = useState("")
  const [confirm, setConfirm] = useState("")
  const [error, setError] = useState("")
  const [busy, setBusy] = useState(false)
  async function submit(event: FormEvent) { event.preventDefault(); setError(""); if (next !== confirm) { setError("New passwords do not match."); return } setBusy(true); try { await readResponse(await fetch("/api/password/change", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": session.csrf_token }, body: JSON.stringify({ current_password: current, new_password: next }) })); onSignedOut() } catch (reason) { setError(reason instanceof Error ? reason.message : "Password change failed.") } finally { setBusy(false) } }
  return <Dialog><DialogTrigger render={<Button variant="outline" />}>Change admin password</DialogTrigger><DialogContent><DialogHeader><DialogTitle>Change admin password</DialogTitle><DialogDescription>All signed-in browsers will be logged out.</DialogDescription></DialogHeader><form className="space-y-4" onSubmit={submit}><Field label="Current password" description="Confirm the existing administrator password."><Input type="password" autoComplete="current-password" value={current} onChange={(event) => setCurrent(event.target.value)} required /></Field><Field label="New password" description="Use at least 12 characters."><Input type="password" autoComplete="new-password" minLength={12} value={next} onChange={(event) => setNext(event.target.value)} required /></Field><Field label="Confirm new password" description="Enter the new password again."><Input type="password" autoComplete="new-password" minLength={12} value={confirm} onChange={(event) => setConfirm(event.target.value)} required /></Field>{error && <p className="text-sm text-destructive" role="alert">{error}</p>}<Button className="w-full" disabled={busy} type="submit">{busy ? "Changing" : "Change password"}</Button></form></DialogContent></Dialog>
}

function ResetTwitchDialog({ busy, onConfirm }: { busy: boolean; onConfirm: () => void }) {
  return <Dialog><DialogTrigger render={<Button variant="destructive" disabled={busy} />}>Reset Twitch login</DialogTrigger><DialogContent className="sm:max-w-md"><DialogHeader><DialogTitle>Reset Twitch login?</DialogTitle><DialogDescription>This removes the current login method's saved Twitch session. Device login will show a new activation code; browser login will require another token. This does not revoke your Twitch browser login.</DialogDescription></DialogHeader><DialogFooter><DialogClose render={<Button variant="outline" />}>Cancel</DialogClose><DialogClose render={<Button variant="destructive" onClick={onConfirm} />}>Reset Twitch login</DialogClose></DialogFooter></DialogContent></Dialog>
}

function DeviceLoginDialog({ busy, onConfirm }: { busy: boolean; onConfirm: () => void }) {
  return <Dialog><DialogTrigger render={<Button variant="outline" disabled={busy} />}><KeyIcon />Device login</DialogTrigger><DialogContent className="sm:max-w-md"><DialogHeader><DialogTitle>Use browser-free Twitch login?</DialogTitle><DialogDescription>The miner will restart in device mode. Activate the code using Twitch on any phone or computer, then close that browser. No browser runs on this server. Your saved browser cookies are kept separately.</DialogDescription></DialogHeader><p className="text-sm leading-relaxed text-muted-foreground">If Twitch revokes this session, you must activate a new code. Automatic token renewal is not guaranteed.</p><DialogFooter><DialogClose render={<Button variant="outline" />}>Cancel</DialogClose><DialogClose render={<Button onClick={onConfirm} />}>Use device login</DialogClose></DialogFooter></DialogContent></Dialog>
}

function AndroidLoginDialog({ busy, loginUrl, onImport }: { busy: boolean; loginUrl: string; onImport: (redirectUrl: string) => Promise<boolean> }) {
  const [open, setOpen] = useState(false)
  const [redirectUrl, setRedirectUrl] = useState("")
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (await onImport(redirectUrl)) { setRedirectUrl(""); setOpen(false) }
  }
  return <Dialog open={open} onOpenChange={(next) => { setOpen(next); if (!next) setRedirectUrl("") }}><DialogTrigger render={<Button disabled={busy || !loginUrl} />}><GlobeIcon />Mobile login</DialogTrigger><DialogContent className="sm:max-w-lg"><DialogHeader><DialogTitle>Sign in with Twitch on your device</DialogTitle><DialogDescription>Open Twitch on this phone or computer, sign in, then copy the final address from the browser and paste it below. DropForge never receives your Twitch password and no browser is launched on the server.</DialogDescription></DialogHeader><ol className="list-decimal space-y-2 pl-5 text-sm text-muted-foreground"><li><a className="font-medium text-primary underline-offset-4 hover:underline" href={loginUrl} target="_blank" rel="noreferrer">Open Twitch mobile login</a>.</li><li>Complete sign-in and approval.</li><li>Copy the entire final address, including <code>#access_token=…</code>.</li></ol><form className="space-y-4" onSubmit={submit}><Field label="Final Twitch address" description="The token is sent only to this DropForge server and Twitch."><Input type="url" autoComplete="off" placeholder="https://www.twitch.tv/#access_token=…" value={redirectUrl} onChange={(event) => setRedirectUrl(event.target.value)} required /></Field><DialogFooter><DialogClose render={<Button type="button" variant="outline" />}>Cancel</DialogClose><Button type="submit" disabled={busy || !redirectUrl.trim()}>{busy ? "Validating" : "Import login"}</Button></DialogFooter></form></DialogContent></Dialog>
}

function ImportTokenDialog({ busy, onImport }: { busy: boolean; onImport: (token: string) => Promise<boolean> }) {
  const [open, setOpen] = useState(false)
  const [token, setToken] = useState("")
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (await onImport(token)) { setToken(""); setOpen(false) }
  }
  return <Dialog open={open} onOpenChange={(next) => { setOpen(next); if (!next) setToken("") }}><DialogTrigger render={<Button variant="outline" disabled={busy} />}><UploadSimpleIcon />Import auth token</DialogTrigger><DialogContent className="sm:max-w-md"><DialogHeader><DialogTitle>Import Twitch session</DialogTitle><DialogDescription>In your signed-in desktop browser, copy only the value of the twitch.tv <code>auth-token</code> cookie. DropForge validates it directly with Twitch before replacing the saved token.</DialogDescription></DialogHeader><form className="space-y-4" onSubmit={submit}><Field label="Twitch auth-token" description="Treat this like a password. It is sent only to this server and Twitch."><Input type="password" autoComplete="off" minLength={20} maxLength={512} value={token} onChange={(event) => setToken(event.target.value)} required /></Field><p className="text-xs leading-relaxed text-muted-foreground">One token may be copied to another installation, but do not run two miners for the same account at once.</p><DialogFooter><DialogClose render={<Button type="button" variant="outline" />}>Cancel</DialogClose><Button type="submit" disabled={busy || token.trim().length < 20}>{busy ? "Validating" : "Validate and import"}</Button></DialogFooter></form></DialogContent></Dialog>
}

function Logs({ logs }: { logs: string[] }) {
  const [query, setQuery] = useState("")
  const [filter, setFilter] = useState<LogFilter>("All")
  const visible = useMemo(() => filterLogs(logs, filter, query), [logs, filter, query])
  const controls = <div className="flex gap-2"><div className="relative min-w-0 flex-1"><MagnifyingGlassIcon className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" /><Input aria-label="Search logs" className="h-9 pl-9 sm:w-64" placeholder="Search logs" value={query} onChange={(event) => setQuery(event.target.value)} /></div><select aria-label="Log category" className="h-9 min-w-0 rounded-lg border border-input bg-background px-2 text-sm" value={filter} onChange={(event) => setFilter(event.target.value as LogFilter)}>{(["All", "Errors", ...logCategories] as LogFilter[]).map((category) => <option key={category}>{category}</option>)}</select></div>
  return <PageFrame title="Logs" description={`Newest first · ${visible.length} of ${logs.length} buffered messages`} actions={controls}>
    <div className="overflow-hidden rounded-xl border border-border bg-card">{visible.length ? visible.map((entry) => <div key={`${entry.index}-${entry.message}`} className="grid grid-cols-[auto_minmax(0,1fr)] items-baseline gap-2 border-b border-border/60 px-3 py-1.5 last:border-0"><Badge variant="secondary" className={cn("h-5 shrink-0 px-1.5 text-[10px]", entry.category === "Drops" && "text-emerald-600 dark:text-emerald-400", entry.category === "Badges" && "text-violet-600 dark:text-violet-400", entry.category === "Authentication" && "text-amber-600 dark:text-amber-400", entry.category === "Network" && "text-cyan-600 dark:text-cyan-400", entry.category === "Mining" && "text-orange-600 dark:text-orange-400", entry.error && "text-destructive")}>{entry.category}</Badge><pre className={cn("min-w-0 whitespace-pre-wrap break-words font-mono text-xs leading-5", entry.error ? "text-destructive" : "text-foreground/85")}>{entry.message}</pre></div>) : <p className="p-8 text-center text-sm text-muted-foreground">{logs.length ? "No messages match your filters." : "No log messages yet."}</p>}</div>
  </PageFrame>
}
