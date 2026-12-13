export type SessionMeta = {
  authenticated: true
  csrf_token: string
  name: string
  version: string
  password_min_length: number
}

export type Benefit = { id?: string; name: string; image_url: string }

export type Drop = {
  id: string
  name: string
  progress: number
  current_minutes: number
  required_minutes: number
  claimed: boolean
  claim_pending?: boolean
  earned: boolean
  period_complete?: boolean | null
  periods_done?: number | null
  repeat_times?: number | null
  next_period_at?: string | null
  is_free_badge: boolean
  claimable: boolean
  starts: string
  ends: string
  benefits: Benefit[]
}

export type Campaign = {
  id: string
  name: string
  game: string
  categories?: string[]
  status: string
  linked: boolean
  eligible: boolean
  active: boolean
  upcoming: boolean
  expired: boolean
  excluded: boolean
  finished: boolean
  required_minutes: number
  progress: number
  starts: string
  ends: string
  allowed_channels: string
  category_image_url: string
  link_url: string
  drops: Drop[]
}

export type Channel = {
  iid: string
  name: string
  status: string
  game: string
  viewers: string
  drops: boolean
  eligible: boolean
  acl_based: boolean
  watching: boolean
}

export type Settings = {
  priority: string[]
  streamers: string[]
  idle_streamer_watch: boolean
  predictions: PredictionSettings
  exclude: string[]
  available_games: string[]
  priority_mode: string
  priority_modes: string[]
  farm_unlinked: boolean
  enable_badges_emotes: boolean
  auto_farm_badges: boolean
  skip_unfinishable_drops: boolean
  available_drops_check: boolean
  trust_allowed_channels: boolean
  proxy: string
  language: string
  languages: string[]
  connection_quality: number
}

export type PredictionSettings = {
  auto_bet: boolean
  always_bet_underdog: boolean
  dry_run: boolean
  risk_level: number
  min_stake: number
  max_stake: number
  reserve: number
  min_users: number
  min_pool: number
  edge_percent: number
  short_window_seconds: number
  short_lead_seconds: number
  long_delay_seconds: number
  long_lead_seconds: number
}

export type Prediction = {
  channel_id: number
  channel: string
  event_id: string
  title: string
  status: string
  created_at: string
  window_seconds: number
  outcomes: { id: string; title: string; color: string; points: number; users: number }[]
  balance: number | null
  tos_accepted: boolean | null
  picked_outcome_id: string
  stake: number
  result: string
  points_won: number | null
  winning_outcome_id: string
  suggested_outcome_id: string
  suggested_outcome_title: string
  suggested_stake: number
  suggested_edge: number
  suggested_fallback: boolean
  closes_at: string
  scheduled_at: string
  decision: string
  last_error: string
  circuit_until: string
  request_ip: string
  request_location: string
  betting_availability: "AVAILABLE" | "RESTRICTED" | "CONDITIONAL" | "UNKNOWN"
  updated_at: string
}

export type NotificationSettings = {
  enabled: boolean
  configured: boolean
  webhook_label: string
  notify_claimed: boolean
  notify_new_drops: boolean
  notify_status: boolean
  notify_operational: boolean
  notify_auth: boolean
}

export type MinerState = {
  login_method?: "browser" | "device"
  android_login_url?: string
  campaign_source?: "twitch" | "third_party" | "pending" | "unavailable"
  auth_alert?: { kind?: string; message?: string; requires_login?: boolean; since?: number }
  status: string
  icon_state: string
  miner: { running: boolean; last_error: string }
  login: { status: string; user_id: string; activation_url: string; user_code: string }
  current_drop: {
    campaign?: string
    game?: string
    rewards?: string
    drop_progress?: number
    campaign_progress?: number
    drop_percent?: string
    campaign_percent?: string
    remaining?: string
    category_image_url?: string
    benefits?: Benefit[]
  }
  channels: Channel[]
  campaigns: Campaign[]
  websockets: { index: number; status: string; topics: number }[]
  settings: Partial<Settings>
  predictions: Prediction[]
  notifications: Partial<NotificationSettings>
  selected_channel_id: string | null
  logs: string[]
}
