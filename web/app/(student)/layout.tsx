import { PageCustomizationProvider } from "@/context/PageCustomizationContext";
import AppShell from "@/components/layout/AppShell";
import { CapabilityAccessProvider } from "@/components/access/CapabilityAccessContext";
import CapabilityGate from "@/components/access/CapabilityGate";
import { ChatRuntimeProvider } from "@/features/chat";
import { ReadingProvider } from "@/context/ReadingContext";
import { Suspense } from "react";
import { WorkspaceRuntimeBoundary } from "@/components/workspaces/WorkspaceRuntimeBoundary";
import StudentNav from "./StudentNav";

export default function StudentLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <CapabilityAccessProvider>
      <PageCustomizationProvider>
        <Suspense>
          <WorkspaceRuntimeBoundary>
            <ChatRuntimeProvider>
              <ReadingProvider>
                <AppShell sidebar={<StudentNav />} homeHref="/student/chat">
                  <CapabilityGate>{children}</CapabilityGate>
                </AppShell>
              </ReadingProvider>
            </ChatRuntimeProvider>
          </WorkspaceRuntimeBoundary>
        </Suspense>
      </PageCustomizationProvider>
    </CapabilityAccessProvider>
  );
}
