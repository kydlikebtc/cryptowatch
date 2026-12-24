import { fetchHealth } from "../api/client.ts";
import { PageHead } from "../components/PageHead.tsx";
import { ResourceView } from "../components/ResourceView.tsx";
import { ADMIN_CONFIG } from "../config.ts";
import { BackupPanel, DisksPanel } from "../features/health/BackupPanels.tsx";
import { BlocksPanel } from "../features/health/BlocksPanel.tsx";
import { OpsHistoryPanel, OpsPanel } from "../features/health/OpsPanels.tsx";
import { RequestsPanel } from "../features/health/RequestsPanel.tsx";
import { ArchivePanel, IngestPanel, StreamsPanel } from "../features/health/RuntimePanels.tsx";
import { SourcesPanel } from "../features/health/SourcesPanel.tsx";
import { useResource } from "../lib/useResource.ts";

const MS = 1000;

export function HealthPage() {
  const resource = useResource(fetchHealth, ADMIN_CONFIG.healthPollMs);
  return (
    <div className="page">
      <PageHead
        title="数据健康"
        sub={`每 ${ADMIN_CONFIG.healthPollMs / MS} 秒自动刷新；时间按本机时区显示`}
      />
      <ResourceView resource={resource}>
        {(health) => (
          <>
            <OpsPanel ops={health.ops} nowMs={health.now_ms} />
            <BlocksPanel health={health} />
            <SourcesPanel health={health} />
            <div className="pair">
              <StreamsPanel sse={health.sse} />
              <IngestPanel ingest={health.ingest} />
            </div>
            <RequestsPanel requests={health.requests} />
            <div className="pair">
              <BackupPanel backup={health.ops.backup} nowMs={health.now_ms} />
              <DisksPanel disks={health.ops.disks} />
            </div>
            <ArchivePanel archive={health.archive} />
            <OpsHistoryPanel recent={health.ops.recent} />
          </>
        )}
      </ResourceView>
    </div>
  );
}
