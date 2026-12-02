export type RegionIntent = "question" | "answer" | "question_and_answer";

export interface NormalizedBBox {
  /** All values are 0..1 in the original image coordinate system. */
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface ImageRegion {
  region_id: string;
  bbox: NormalizedBBox;
  intent: RegionIntent;
  order: number;
}

export const REGION_INTENTS: Array<{ value: RegionIntent; label: string }> = [
  { value: "question", label: "题目" },
  { value: "answer", label: "作答" },
  { value: "question_and_answer", label: "题目+作答" },
];

export function clamp01(value: number): number {
  return Math.max(0, Math.min(1, value));
}

export function normalizeRegion(region: ImageRegion): ImageRegion {
  const bbox = region.bbox;
  const x = clamp01(Number(bbox.x) || 0);
  const y = clamp01(Number(bbox.y) || 0);
  return {
    ...region,
    bbox: {
      x,
      y,
      width: Math.max(0, Math.min(1 - x, Number(bbox.width) || 0)),
      height: Math.max(0, Math.min(1 - y, Number(bbox.height) || 0)),
    },
  };
}

export function regionLabel(intent: RegionIntent): string {
  return REGION_INTENTS.find((item) => item.value === intent)?.label ?? intent;
}
