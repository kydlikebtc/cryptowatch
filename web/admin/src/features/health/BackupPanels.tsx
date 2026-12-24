import { Chip } from "../../../../src/components/badges.tsx";
import { Panel } from "../../../../src/components/Panel.tsx";
import { StateView } from "../../../../src/components/StateView.tsx";
import { DASH, fmtPct } from "../../../../src/lib/format.ts";
import type { Ops } from "../../api/schemas.ts";
import { DataTable } from "../../components/DataTable.tsx";
import type { Column } from "../../components/DataTable.tsx";
import { When } from "../../components/When.tsx";
import { fmtBytes } from "../../lib/format.ts";

type Backup = Ops["backup"];
type Disk = NonNullable<Ops["disks"]>[number];

const MISSING_TEXT: Readonly<Record<Exclude<Backup["state"], "present">, string>> = {
  off: "没有设置备份状态文件（RELAY_OPS_BACKUP_STATUS_PATH）",
  missing: "还没有备份记录",
  unreadable: "备份状态文件读不出来",
};

export function BackupPanel({ backup, nowMs }: { readonly backup: Backup; readonly nowMs: number }) {
  if (backup.state !== "present") {
    return (
      <Panel title="上次备份">
        <StateView kind={backup.state === "unreadable" ? "error" : "no_data"} title={MISSING_TEXT[backup.state]} />
      </Panel>
    );
  }
  return (
    <Panel title="上次备份">
      <dl className="facts">
        <dt>完成</dt>
        <dd>
          <When ms={backup.finished_ms} nowMs={nowMs} />{" "}
          {backup.ok ? <Chip tone="accent">成功</Chip> : <Chip tone="warn">{`失败 ${backup.failures} 项`}</Chip>}
        </dd>
        <dt>上次成功</dt>
        <dd>{backup.last_ok_ms === null ? "没有记录" : <When ms={backup.last_ok_ms} nowMs={nowMs} />}</dd>
        {backup.shrunk.length === 0 ? null : (
          <>
            <dt>明显变小</dt>
            <dd>{`${backup.shrunk.join("、")}：比之前的备份小了一半以上，请核对源库有没有被清空过`}</dd>
          </>
        )}
      </dl>
    </Panel>
  );
}

function freeShare({ free_bytes, total_bytes }: Disk): string {
  return total_bytes === 0 ? DASH : fmtPct((free_bytes / total_bytes) * 100, { digits: 1, signed: false });
}

const DISK_COLUMNS: readonly Column<Disk>[] = [
  { header: "位置", render: (disk) => disk.name },
  { header: "剩余", align: "right", render: (disk) => <span className="num">{fmtBytes(disk.free_bytes)}</span> },
  { header: "总量", align: "right", render: (disk) => <span className="num">{fmtBytes(disk.total_bytes)}</span> },
  { header: "剩余占比", align: "right", render: (disk) => <span className="num">{freeShare(disk)}</span> },
];

export function DisksPanel({ disks }: Pick<Ops, "disks">) {
  return (
    <Panel title="磁盘空间" meta="中继的数据与归档所在的磁盘">
      {disks === null ? (
        <StateView kind="error" title="磁盘空间读不出来，详见中继日志" />
      ) : (
        <DataTable caption="磁盘空间" columns={DISK_COLUMNS} rows={disks} rowKey={(disk) => disk.name} />
      )}
    </Panel>
  );
}
