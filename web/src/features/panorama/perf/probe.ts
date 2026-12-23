import { frameDurations } from "./frameStats.ts";

/** 挂在页面上、由测量脚本调用的探针。 */
export type RepaintTrigger = "theme" | "scale" | "block";

/** 超过 50 ms 的长帧；blockingMs 是其中主线程不能响应输入的时长，接近 0 说明不是脚本拖慢的。 */
export interface LongFrame {
  readonly atMs: number;
  readonly durationMs: number;
  readonly blockingMs: number;
}

export interface FrameSamples {
  readonly durations: readonly number[];
  /** 浏览器不支持长帧观察时为 null。 */
  readonly longFrames: readonly LongFrame[] | null;
}

export interface PanoramaProbe {
  /** 开始按帧记录时间戳。 */
  readonly startFrames: () => void;
  /** 停止记录，返回每一帧的耗时（毫秒）与其间的长帧。 */
  readonly stopFrames: () => FrameSamples;
  /** 触发一次整图重绘，返回主线程从触发到本帧绘制提交完的耗时（毫秒）。 */
  readonly repaint: (trigger: RepaintTrigger) => Promise<number>;
}

export interface ProbeDeps {
  readonly root: HTMLElement;
  /** 备好一份新数据（内容相同、对象全新），不计入耗时。 */
  readonly prepareBlocks: () => void;
  /** 把备好的数据放进块存储，让所有图层都判定为变化。 */
  readonly reloadBlocks: () => Promise<void>;
}

/** 换主题：每一层都要按新颜色重画。换字号档：分区尺寸变化，两张位图也要重新分配。 */
function flip(root: HTMLElement, trigger: "theme" | "scale"): void {
  if (trigger === "theme") root.dataset["theme"] = root.dataset["theme"] === "light" ? "dark" : "light";
  else root.dataset["scale"] = root.dataset["scale"] === "3" ? "2" : "3";
}

/**
 * 在一帧的开头触发变化，再投递一个宏任务：它要等这一帧的样式、布局、绘制都提交之后才轮到，
 * 所以两者之差就是主线程完成整帧的耗时。
 */
function timeFrame(change: () => Promise<void> | void): Promise<number> {
  return new Promise((resolve, reject) => {
    requestAnimationFrame(() => {
      const started = performance.now();
      const finish = (): void => {
        const channel = new MessageChannel();
        channel.port1.onmessage = () => {
          channel.port1.close();
          resolve(performance.now() - started);
        };
        channel.port2.postMessage(null);
      };
      Promise.resolve(change()).then(finish, reject);
    });
  });
}

const LONG_FRAME = "long-animation-frame";

/** 标准库类型里还没有这个条目，只声明用到的字段。 */
type LongFrameEntry = PerformanceEntry & { readonly blockingDuration?: number };

function toLongFrame(entry: LongFrameEntry): LongFrame {
  return { atMs: entry.startTime, durationMs: entry.duration, blockingMs: entry.blockingDuration ?? 0 };
}

/** 开始收集长帧，返回「停止并取回」的函数。 */
function watchLongFrames(): () => readonly LongFrame[] | null {
  const supported =
    typeof PerformanceObserver !== "undefined" && PerformanceObserver.supportedEntryTypes.includes(LONG_FRAME);
  if (!supported) return () => null;
  let found: readonly LongFrame[] = [];
  const observer = new PerformanceObserver((list) => {
    found = [...found, ...list.getEntries().map(toLongFrame)];
  });
  observer.observe({ type: LONG_FRAME });
  return () => {
    const rest = observer.takeRecords().map(toLongFrame);
    observer.disconnect();
    return [...found, ...rest];
  };
}

export function createProbe({ root, prepareBlocks, reloadBlocks }: ProbeDeps): PanoramaProbe {
  let stamps: number[] = [];
  let handle: number | null = null;
  let takeLongFrames = (): readonly LongFrame[] | null => null;
  const tick = (now: number): void => {
    stamps.push(now);
    handle = requestAnimationFrame(tick);
  };
  return {
    startFrames: () => {
      if (handle !== null) cancelAnimationFrame(handle);
      stamps = [];
      takeLongFrames();
      takeLongFrames = watchLongFrames();
      handle = requestAnimationFrame(tick);
    },
    stopFrames: () => {
      if (handle !== null) cancelAnimationFrame(handle);
      handle = null;
      const longFrames = takeLongFrames();
      takeLongFrames = () => null;
      return { durations: frameDurations(stamps), longFrames };
    },
    repaint: (trigger) => {
      if (trigger === "block") {
        prepareBlocks();
        return timeFrame(reloadBlocks);
      }
      return timeFrame(() => {
        flip(root, trigger);
      });
    },
  };
}
