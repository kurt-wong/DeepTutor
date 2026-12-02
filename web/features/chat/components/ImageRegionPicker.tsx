"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  ImageRegion,
  REGION_INTENTS,
  RegionIntent,
  clamp01,
  normalizeRegion,
  regionLabel,
} from "@/features/chat/model/image-regions";

type DragMode =
  | { kind: "draw"; startX: number; startY: number; currentX: number; currentY: number }
  | { kind: "move"; id: string; startX: number; startY: number; origin: ImageRegion["bbox"] }
  | {
      kind: "resize";
      id: string;
      corner: "nw" | "ne" | "sw" | "se";
      startX: number;
      startY: number;
      origin: ImageRegion["bbox"];
    };

interface Props {
  open: boolean;
  imageUrl: string;
  initialRegions?: ImageRegion[];
  onClose: () => void;
  onSave: (regions: ImageRegion[]) => void;
}

function makeId(index: number): string {
  return `region_${Date.now().toString(36)}_${index}`;
}

export default function ImageRegionPicker({
  open,
  imageUrl,
  initialRegions = [],
  onClose,
  onSave,
}: Props) {
  const [regions, setRegions] = useState<ImageRegion[]>(initialRegions);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [drag, setDrag] = useState<DragMode | null>(null);
  const overlayRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    setRegions(initialRegions.map(normalizeRegion));
    setActiveId(null);
    setDrag(null);
  }, [open, imageUrl, initialRegions]);

  const point = useCallback((event: PointerEvent | React.PointerEvent) => {
    const rect = overlayRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    return {
      x: clamp01((event.clientX - rect.left) / rect.width),
      y: clamp01((event.clientY - rect.top) / rect.height),
    };
  }, []);

  useEffect(() => {
    if (!drag) return;
    const onMove = (event: PointerEvent) => {
      const current = point(event);
      if (!current) return;
      if (drag.kind === "draw") {
        setDrag({ ...drag, currentX: current.x, currentY: current.y });
        return;
      }
      const dx = current.x - drag.startX;
      const dy = current.y - drag.startY;
      setRegions((previous) =>
        previous.map((region) => {
          if (region.region_id !== drag.id) return region;
          if (drag.kind === "move") {
            const x = clamp01(drag.origin.x + dx);
            const y = clamp01(drag.origin.y + dy);
            return normalizeRegion({
              ...region,
              bbox: {
                ...region.bbox,
                x,
                y,
                width: Math.min(drag.origin.width, 1 - x),
                height: Math.min(drag.origin.height, 1 - y),
              },
            });
          }
          const origin = drag.origin;
          const next = { ...origin };
          const toX = clamp01(origin.x + origin.width + dx);
          const toY = clamp01(origin.y + origin.height + dy);
          if (drag.corner === "nw") {
            next.x = clamp01(origin.x + dx);
            next.y = clamp01(origin.y + dy);
            next.width = Math.max(0.01, origin.x + origin.width - next.x);
            next.height = Math.max(0.01, origin.y + origin.height - next.y);
          } else if (drag.corner === "ne") {
            next.y = clamp01(origin.y + dy);
            next.width = Math.max(0.01, toX - origin.x);
            next.height = Math.max(0.01, origin.y + origin.height - next.y);
          } else if (drag.corner === "sw") {
            next.x = clamp01(origin.x + dx);
            next.width = Math.max(0.01, origin.x + origin.width - next.x);
            next.height = Math.max(0.01, toY - origin.y);
          } else {
            next.width = Math.max(0.01, toX - origin.x);
            next.height = Math.max(0.01, toY - origin.y);
          }
          return normalizeRegion({ ...region, bbox: next });
        }),
      );
    };
    const onUp = () => setDrag(null);
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
  }, [drag, point]);

  if (!open) return null;

  const active = regions.find((region) => region.region_id === activeId) ?? null;

  const startDraw = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    const current = point(event);
    if (!current) return;
    setDrag({
      kind: "draw",
      startX: current.x,
      startY: current.y,
      currentX: current.x,
      currentY: current.y,
    });
    setActiveId(null);
  };

  const finishDraw = () => {
    if (!drag || drag.kind !== "draw") return;
    const x = Math.min(drag.startX, drag.currentX);
    const y = Math.min(drag.startY, drag.currentY);
    const width = Math.abs(drag.currentX - drag.startX);
    const height = Math.abs(drag.currentY - drag.startY);
    setDrag(null);
    if (width < 0.015 || height < 0.015) return;
    const region: ImageRegion = normalizeRegion({
      region_id: makeId(regions.length + 1),
      bbox: { x, y, width, height },
      intent: "question",
      order: regions.length + 1,
    });
    setRegions((previous) => [...previous, region]);
    setActiveId(region.region_id);
  };

  const beginMove = (event: React.PointerEvent, region: ImageRegion) => {
    event.stopPropagation();
    const current = point(event);
    if (!current) return;
    setActiveId(region.region_id);
    setDrag({
      kind: "move",
      id: region.region_id,
      startX: current.x,
      startY: current.y,
      origin: { ...region.bbox },
    });
  };

  const beginResize = (
    event: React.PointerEvent,
    region: ImageRegion,
    corner: "nw" | "ne" | "sw" | "se",
  ) => {
    event.stopPropagation();
    const current = point(event);
    if (!current) return;
    setActiveId(region.region_id);
    setDrag({
      kind: "resize",
      id: region.region_id,
      corner,
      startX: current.x,
      startY: current.y,
      origin: { ...region.bbox },
    });
  };

  const updateIntent = (id: string, intent: RegionIntent) => {
    setRegions((previous) =>
      previous.map((region) => (region.region_id === id ? { ...region, intent } : region)),
    );
  };

  const removeRegion = (id: string) => {
    setRegions((previous) =>
      previous
        .filter((region) => region.region_id !== id)
        .map((region, index) => ({ ...region, order: index + 1 })),
    );
    if (activeId === id) setActiveId(null);
  };

  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/50 p-4">
      <div className="flex max-h-[92vh] w-full max-w-6xl flex-col overflow-hidden rounded-2xl border border-[var(--border)] bg-[var(--background)] shadow-2xl">
        <div className="flex items-center justify-between gap-3 border-b border-[var(--border)] px-4 py-3">
          <div>
            <h2 className="text-sm font-semibold text-[var(--foreground)]">选择图片中的题目区域</h2>
            <p className="mt-0.5 text-xs text-[var(--muted-foreground)]">
              拖动空白处新建矩形；拖动框移动；拖四角缩放。可添加多个区域。
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-[var(--border)] px-3 py-1.5 text-xs text-[var(--foreground)] hover:bg-[var(--muted)]"
          >
            取消
          </button>
        </div>

        <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-auto p-4 lg:flex-row">
          <div className="flex min-h-0 flex-1 items-center justify-center overflow-auto rounded-xl border border-[var(--border)] bg-[var(--muted)]/30 p-3">
            <div className="relative inline-block max-h-full max-w-full select-none">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={imageUrl}
                alt="待选区图片"
                draggable={false}
                className="block max-h-[68vh] max-w-full object-contain"
              />
              <div
                ref={overlayRef}
                className="absolute inset-0 cursor-crosshair touch-none"
                onPointerDown={startDraw}
                onPointerUp={finishDraw}
              >
                {regions.map((region) => (
                  <div
                    key={region.region_id}
                    className={`absolute border-2 ${
                      activeId === region.region_id
                        ? "border-amber-500 bg-amber-400/15"
                        : "border-sky-500 bg-sky-400/10"
                    }`}
                    style={{
                      left: `${region.bbox.x * 100}%`,
                      top: `${region.bbox.y * 100}%`,
                      width: `${region.bbox.width * 100}%`,
                      height: `${region.bbox.height * 100}%`,
                    }}
                    onPointerDown={(event) => beginMove(event, region)}
                  >
                    <span className="absolute -top-6 left-0 rounded bg-black/70 px-1.5 py-0.5 text-[10px] text-white">
                      {regionLabel(region.intent)} · {region.order}
                    </span>
                    {(["nw", "ne", "sw", "se"] as const).map((corner) => (
                      <button
                        key={corner}
                        type="button"
                        aria-label={`缩放 ${corner}`}
                        className={`absolute h-3 w-3 rounded-sm border border-white bg-slate-900 ${
                          corner === "nw"
                            ? "-left-1.5 -top-1.5 cursor-nwse-resize"
                            : corner === "ne"
                              ? "-right-1.5 -top-1.5 cursor-nesw-resize"
                              : corner === "sw"
                                ? "-bottom-1.5 -left-1.5 cursor-nesw-resize"
                                : "-bottom-1.5 -right-1.5 cursor-nwse-resize"
                        }`}
                        onPointerDown={(event) => beginResize(event, region, corner)}
                      />
                    ))}
                  </div>
                ))}
                {drag?.kind === "draw" ? (
                  <div
                    className="pointer-events-none absolute border-2 border-dashed border-amber-400 bg-amber-300/10"
                    style={{
                      left: `${Math.min(drag.startX, drag.currentX) * 100}%`,
                      top: `${Math.min(drag.startY, drag.currentY) * 100}%`,
                      width: `${Math.abs(drag.currentX - drag.startX) * 100}%`,
                      height: `${Math.abs(drag.currentY - drag.startY) * 100}%`,
                    }}
                  />
                ) : null}
              </div>
            </div>
          </div>

          <div className="w-full shrink-0 lg:w-80">
            <div className="mb-2 flex items-center justify-between">
              <span className="text-xs font-medium text-[var(--foreground)]">
                已选 {regions.length} 个区域
              </span>
              <button
                type="button"
                onClick={() => {
                  setRegions([]);
                  setActiveId(null);
                }}
                className="text-[11px] text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
              >
                清空
              </button>
            </div>
            <div className="space-y-2">
              {regions.length === 0 ? (
                <p className="rounded-lg border border-dashed border-[var(--border)] p-3 text-xs text-[var(--muted-foreground)]">
                  还没有选区。在左侧图片上拖出一个框开始。
                </p>
              ) : null}
              {regions.map((region) => (
                <div
                  key={region.region_id}
                  className={`rounded-lg border p-2 ${
                    activeId === region.region_id
                      ? "border-amber-400 bg-amber-50/60"
                      : "border-[var(--border)]"
                  }`}
                  onClick={() => setActiveId(region.region_id)}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-medium">区域 {region.order}</span>
                    <button
                      type="button"
                      onClick={() => removeRegion(region.region_id)}
                      className="text-[11px] text-red-600"
                    >
                      删除
                    </button>
                  </div>
                  <select
                    value={region.intent}
                    onChange={(event) => updateIntent(region.region_id, event.target.value as RegionIntent)}
                    className="mt-2 w-full rounded border border-[var(--border)] bg-[var(--background)] px-2 py-1 text-xs"
                  >
                    {REGION_INTENTS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                  <p className="mt-1 text-[10px] text-[var(--muted-foreground)]">
                    x={region.bbox.x.toFixed(3)} y={region.bbox.y.toFixed(3)} w=
                    {region.bbox.width.toFixed(3)} h={region.bbox.height.toFixed(3)}
                  </p>
                </div>
              ))}
            </div>
            <p className="mt-3 text-[11px] leading-5 text-[var(--muted-foreground)]">
              只选择题目区域：系统会讲解，不生成判分记录。选择作答区域：才进入判题链。
            </p>
          </div>
        </div>

        <div className="flex items-center justify-between gap-3 border-t border-[var(--border)] px-4 py-3">
          <span className="text-[11px] text-[var(--muted-foreground)]">
            区域坐标按原图归一化保存，缩放浏览器不会改变位置。
          </span>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-[var(--border)] px-3 py-1.5 text-xs hover:bg-[var(--muted)]"
            >
              取消
            </button>
            <button
              type="button"
              onClick={() => onSave(regions.map(normalizeRegion))}
              className="rounded-lg bg-[var(--primary)] px-4 py-1.5 text-xs font-medium text-white disabled:opacity-50"
              disabled={regions.length === 0}
            >
              保存选区
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
