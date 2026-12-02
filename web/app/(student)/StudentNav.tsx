"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { BookOpen, ClipboardList, MessageSquare, PencilLine, Settings } from "lucide-react";

const items = [
  { href: "/student/chat", label: "Chat", icon: MessageSquare },
  { href: "/student/practice", label: "练习", icon: PencilLine },
  { href: "/student/records", label: "学习记录", icon: ClipboardList },
  { href: "/student/papers", label: "题库", icon: BookOpen },
  { href: "/student/settings", label: "设置", icon: Settings },
];

export default function StudentNav() {
  const pathname = usePathname();
  return (
    <nav className="flex h-full w-[220px] shrink-0 flex-col border-r border-[var(--border)] bg-[var(--card)] p-3">
      <div className="px-2 py-3 text-sm font-semibold tracking-wide">AITutors</div>
      <div className="mt-2 space-y-1">
        {items.map((item) => {
          const Icon = item.icon;
          const active = pathname === item.href || pathname.startsWith(item.href + "/");
          return (
            <Link
              key={item.href}
              href={item.href}
              className={`flex items-center gap-2 rounded-lg px-3 py-2 text-sm transition ${
                active
                  ? "bg-[var(--primary)]/10 font-medium text-[var(--primary)]"
                  : "text-[var(--muted-foreground)] hover:bg-[var(--muted)]/60 hover:text-[var(--foreground)]"
              }`}
            >
              <Icon size={16} strokeWidth={1.8} />
              {item.label}
            </Link>
          );
        })}
      </div>
      <p className="mt-auto px-2 text-[11px] leading-5 text-[var(--muted-foreground)]">
        学习以 Chat 为主；题库保存原始 PDF 试卷。
      </p>
    </nav>
  );
}
