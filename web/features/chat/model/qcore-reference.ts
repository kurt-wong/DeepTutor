export interface QCoreReference {
  question_id: string;
  revision_id: string;
  region_id: string;
  match_status: "auto_confirmed" | "user_confirmed";
}

export interface QCoreCandidate {
  question_id?: string;
  revision_id?: string;
  score?: number;
  printed_number?: string | number | null;
  question_type?: string | null;
  source_document_id?: string | null;
  source_page?: number | null;
  title?: string | null;
  [key: string]: unknown;
}

export interface QCoreRegionResult {
  index: number;
  region_id?: string;
  intent?: string;
  ocr_text?: string;
  decision?: string;
  match_status?: string;
  requires_confirmation?: boolean;
  matched?: boolean;
  candidates?: QCoreCandidate[];
  question?: Record<string, unknown> | null;
  unknown_session_id?: string | null;
  created_learning_record?: boolean;
}
