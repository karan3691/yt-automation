export type Any = Record<string, unknown>
export type ShotType = 'photo' | 'video'
export interface Scene {
  label: string; visual: string; search_query?: string; narration: string; caption?: string; asset_id?: number
  shot_type?: ShotType | null; shot_intent?: string
  trim_start?: number; trim_end?: number; crop?: number
}
export interface EditorDraft {
  title: string; description: string; scenes: Scene[]; voice?: string; music_id: number | null
  synthetic: boolean; made_for_kids: boolean; base_version: number; saved_at?: string
}
export interface Job {
  id: number; kind: string; state: string; project_id: number | null; run_at: string; created: string
  error?: string; attempts: number; publish_at?: string
  previews?: {name: string; url: string; duration: number}[]; alternative?: string; opening?: Scene
  clips?: { url: string; score: number; text: string; start: number; end: number }[]
}
export interface Upload {
  youtube_id: string; stage: string; publish_at?: string; created: string; checked_at?: string; committed: number
  size?: number; privacy?: string
}
export interface Source {url: string; title: string; publisher: string; published?: string; excerpt?: string}
export interface Project {
  id: number; title: string; topic: string; category: string; stage: string; created: string
  candidate_id?: number; job_queued?: boolean; draft_voice?: string; editor_draft?: EditorDraft
  rendered_at?: string; sample?: boolean; style?: string; voice?: string; version: number
  duration?: number; quality?: number; engagement_score?: number; approved: boolean; music_id?: number; madeForKids?: boolean; synthetic?: boolean
  metadata?: {description: string; hook: string; alternatives: string[]}
  metadata_edit?: {description: string}; script_description?: string
  rights_status?: string; files: Record<string, string>; upload?: Upload
  scenes?: Scene[]; research?: Source[]; references?: Source[]
  timeline?: (Scene & {id: number; start: number; end: number})[]
  performance?: Record<string, {metrics?: Record<string, number>; published_at?: string} | MetricRow | null>
  claims?: {claim: string; status: string; sources: string[]; confidence: string}[]
  report?: {score: number; technical_score?: number; engagement_score?: number; passed: boolean; checks: Record<string, boolean>; warnings?: string[]; failures?: string[];
    issues?: {sentence?: string; scene?: number; source_url?: string; source_title?: string; matched_text?: string}[];
    engagement_review?: {hook: string; hook_finish: number; first_cut: number; max_scene?: number; scene_count?: number; headline: string; engagement_score?: number; engagement_passed?: boolean; warnings: string[]}}
}
export interface Trend {
  id: number; title: string; category: string; score: number | null; score_coverage: number; score_basis_title?: string; state: string; eligibility: string; adjustment: number
  keywords: string[]; regions: string[]; velocity_kind?: string; views_per_hour?: number; last_seen: string
  breakdown: Record<string, number | null>
  signals: {provider: string; url: string; published: string; external_id?: string; title: string}[]
}
export interface Provider {id: number; name: string; items: number; error?: string; last_fetch: string}
export interface Rights {
  id: number; name: string; kind: string; acquisition?: string; project_id?: number; source_url: string; license: string; creator: string; commercial: boolean
  modifications: boolean; attribution?: string; evidence: string; approved: boolean; checksum: string; verified_at?: string
}
export interface MediaArchive {category: string; name: string; source: string}
export interface Preferences {
  channel_name: string; regions: string[]; timezone: string; categories: string[]; slots: string[]; production_time: string
  daily_limit: number; quality: number; buffer: number; model: string; model_provider: string; voice_provider: string
  voice: string; speed: number; style: string; caption_font: string; caption_size: number; caption_box: boolean; caption_highlight: boolean; hook_overlay?: boolean; scene_transitions?: boolean; default_music_id?: number | null; mode: string; public_enabled: boolean; recurring: boolean; paused: boolean
  daily_cost: number; monthly_cost: number; storage_gb: number; weights: Record<string, number>; extra_feeds: string[]; pronunciations: Record<string,string>
  media_providers?: Record<string, boolean>
  media_archives?: MediaArchive[]
}
export interface Settings {
  preferences: Preferences; channel: {external_id?: string; title?: string; subscribers?: number}
  stock_media_configured?: boolean
  media_providers?: Record<string, {configured: boolean; key_required?: boolean; last_error?: string | null; remaining?: string | null; reset?: string | null}>
  scene_check?: {model: string | null; available: boolean; detail: string}
  categories: string[]; styles: string[]; voices: string[]; youtube_key_configured: boolean
  oauth_client_configured: boolean; public_project_verified: boolean; storage_bytes: number
  usage: Record<string, number>; quota: Record<string, number>
}
export interface Event {id: number; message: string; severity: string; created: string; project_id?: number}
export type MetricRow = Record<string, number | string>
export interface MetricSeries {
  rows?: MetricRow[]; unavailable?: Record<string,string>; category?: string; hook?: string; style?: string
  duration?: number; age_hours?: number; metrics?: Record<string, number>; published_at?: string; video_id?: string
}
export type Analytics = {series: Record<string, MetricSeries>; learning: Record<string, number>}

export async function api<T>(url: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch('/api' + url, {
    method,
    headers: method === 'GET' ? {} : {
      'X-Autopilot-Request': '1', ...(body instanceof FormData ? {} : {'Content-Type': 'application/json'}),
    },
    body: body instanceof FormData ? body : body === undefined ? undefined : JSON.stringify(body),
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    throw new Error(typeof payload?.detail === 'string' ? payload.detail : `Request failed (${response.status})`)
  }
  return response.json()
}

export const stages = ['Discovered', 'Researching', 'Scripting', 'Acquiring Media', 'Generating Voice',
  'Editing', 'Quality Review', 'Ready', 'Uploading', 'Scheduled', 'Published']
export const dateLabel = (v?: string) => v ? new Intl.DateTimeFormat(undefined, {month: 'short', day: 'numeric',
  hour: 'numeric', minute: '2-digit'}).format(new Date(v)) : '—'
export const number = (v?: number) => v === undefined ? '—' : new Intl.NumberFormat().format(v)
export const modeLabel = (mode?: string) => ({dry_run: 'Dry run', review: 'Review', autopilot: 'Autopilot'}[mode || ''] || 'Loading')
export const labelFor = (key: string) => ({
  momentum: 'Trend momentum', engagement: 'Engagement velocity', story: 'Story potential', visual: 'Visual potential',
  audience: 'Audience relevance', competition: 'Competition', channel: 'Channel relevance',
}[key] || key)
