export type Point = { lat: number; lon: number };

export type EconomicsBaseline = {
  crop_id: string;
  yield_c_ha: number | null;
  yield_estimated: boolean;
  yield_period: string | null;
  yield_scope: string | null;
  price_rub_t: number | null;
  price_period: string | null;
  price_scope: string | null;
  seed_cost_rub_ha: number | null;
  fertilizer_cost_rub_ha: number | null;
};

export type EconomicsContext = {
  soil_ph: number | null;
  annual_precipitation_mm: number | null;
  mean_temperature_c: number | null;
  climate_period: string | null;
  demo_as_of?: string | null;
};

export type DemoDescription =
  | { enabled: false }
  | { enabled: true; as_of: string; scenarios: Record<string, Point> };

export type DemoSnapshot = { enabled: boolean; as_of: string; scenario: string | null };

export type ForecastDay = {
  date: string;
  temperature_max_c: number | null;
  temperature_min_c: number | null;
  precipitation_mm: number | null;
};

export type Forecast = {
  source: string;
  available: boolean;
  timezone: string;
  retrieved_at: string;
  days: ForecastDay[];
  temperature_unit: string;
  precipitation_unit: string;
  reason: string | null;
  partial: boolean;
};

export type SourceStatus = {
  name: string;
  source?: string;
  available: boolean;
  partial?: boolean;
  reason?: string | null;
};

export type CropProfile = {
  id: string;
  name: string;
  form: string | null;
  optimal: Record<'temperature' | 'annual_precipitation' | 'soil_ph', [number, number] | null>;
  care: string;
};

export type CropSelection = {
  recommendation_ids?: string[];
  care_advice?: Record<string, string> | null;
};

export type AdvisorResult = CropSelection & {
  kind?: 'analysis';
  point: Point;
  question: string;
  recommendation_ids: string[];
  forecast: Forecast;
  sources: Record<string, SourceStatus>;
  answer?: string;
  model?: { name?: string; available?: boolean; reason?: string | null };
  demo?: DemoSnapshot;
};

export type ConversationReply = CropSelection & {
  kind: 'conversation';
  point: Point | null;
  question: string;
  answer: string;
  model?: AdvisorResult['model'];
  demo?: DemoSnapshot;
  forecast?: Forecast;
  sources?: Record<string, SourceStatus>;
};

export type ResultSnapshot = {
  result: AdvisorResult | ConversationReply;
};

export type ChatSummary = {
  id: string;
  owner_id: string;
  adk_session_id: string;
  point: Point | null;
  created_at: string;
  updated_at: string;
  history_version?: number;
};

export type ChatRun = {
  id: string;
  chat_id: string;
  question: string;
  idempotency_key: string | null;
  point: Point | null;
  status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled';
  result_snapshot: ResultSnapshot | null;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
  history_version?: number;
  replace_message_id?: string | null;
};

export type ChatDetail = ChatSummary & {
  messages: ({ id?: string; role: string; text: string; run_id?: string | null } & CropSelection)[];
  runs: ChatRun[];
};

export type Session = { id: string; username: string; csrf_token: string };

export type WorkflowEvent =
  | { kind: 'started'; run_id: string; point: Point | null; history_version?: number }
  | ({ kind: 'source_status'; run_id: string } & SourceStatus)
  | { kind: 'comparison_ready'; run_id: string; recommendation_ids: string[] }
  | ({ kind: 'completed'; run_id: string } & ResultSnapshot)
  | { kind: 'run_error'; run_id: string; reason: string };
