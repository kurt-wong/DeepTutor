"use client";

import { useEffect, useState } from "react";

const DEFAULTS = {
  fontSize: "16",
  lineHeight: "1.8",
  width: "720",
  theme: "system",
};

export default function StudentSettingsPage() {
  const [settings, setSettings] = useState(DEFAULTS);

  useEffect(() => {
    try {
      const raw = localStorage.getItem("aitutors.student.display");
      if (raw) setSettings({ ...DEFAULTS, ...JSON.parse(raw) });
    } catch {
      /* ignore malformed local preferences */
    }
  }, []);

  const update = (key: keyof typeof DEFAULTS, value: string) => {
    const next = { ...settings, [key]: value };
    setSettings(next);
    try {
      localStorage.setItem("aitutors.student.display", JSON.stringify(next));
    } catch {
      /* private mode */
    }
  };

  return (
    <div className="mx-auto max-w-3xl px-6 py-8">
      <h1 className="text-xl font-semibold">学习偏好</h1>
      <p className="mt-1 text-sm text-[var(--muted-foreground)]">
        这里只保存个人显示偏好；模型、数据库、OCR 等系统配置不在学生端开放。
      </p>

      <div className="mt-6 space-y-5 rounded-xl border border-[var(--border)] bg-[var(--card)] p-5">
        <label className="block">
          <span className="text-sm font-medium">主题</span>
          <select
            className="mt-2 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-sm"
            value={settings.theme}
            onChange={(event) => update("theme", event.target.value)}
          >
            <option value="system">跟随系统</option>
            <option value="light">浅色</option>
            <option value="dark">深色</option>
          </select>
        </label>
        <label className="block">
          <span className="text-sm font-medium">正文字号（px）</span>
          <input
            type="range"
            min="13"
            max="22"
            value={settings.fontSize}
            onChange={(event) => update("fontSize", event.target.value)}
            className="mt-2 w-full"
          />
          <span className="text-xs text-[var(--muted-foreground)]">{settings.fontSize}px</span>
        </label>
        <label className="block">
          <span className="text-sm font-medium">行距</span>
          <input
            type="range"
            min="1.3"
            max="2.2"
            step="0.1"
            value={settings.lineHeight}
            onChange={(event) => update("lineHeight", event.target.value)}
            className="mt-2 w-full"
          />
          <span className="text-xs text-[var(--muted-foreground)]">{settings.lineHeight}</span>
        </label>
        <label className="block">
          <span className="text-sm font-medium">内容宽度（px）</span>
          <input
            type="range"
            min="560"
            max="1000"
            step="20"
            value={settings.width}
            onChange={(event) => update("width", event.target.value)}
            className="mt-2 w-full"
          />
          <span className="text-xs text-[var(--muted-foreground)]">{settings.width}px</span>
        </label>
      </div>
      <p className="mt-4 text-xs text-[var(--muted-foreground)]">
        这些偏好保存在本机浏览器；后续可接入现有 PageCustomization 主题系统。
      </p>
    </div>
  );
}
