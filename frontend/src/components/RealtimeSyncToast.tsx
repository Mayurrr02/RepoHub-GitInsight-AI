import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { getLatestSyncJob, getSyncJobStatus, SyncJobStatus } from '../api/repositories';
import { WSEvent } from '../lib/useWebSocket';
import { useSyncStore } from '../store/sync';

type SyncUIStatus = 'idle' | 'running' | 'completed' | 'partial' | 'failed';

export function RealtimeSyncToast({ lastEvent }: { lastEvent: WSEvent | null }) {
  const queryClient = useQueryClient();
  const activeJobId = useSyncStore((s) => s.activeJobId);
  const startJob = useSyncStore((s) => s.startJob);
  const clearJob = useSyncStore((s) => s.clearJob);

  const [syncState, setSyncState] = useState<{
    visible: boolean;
    jobId: number | null;
    progress: number;
    step: string;
    status: SyncUIStatus;
  }>({
    visible: false,
    jobId: null,
    progress: 0,
    step: '',
    status: 'idle',
  });

  const hideTimerRef = useRef<number | null>(null);
  const invalidatedJobsRef = useRef<Set<number>>(new Set());

  const clearHideTimer = useCallback(() => {
    if (hideTimerRef.current !== null) {
      window.clearTimeout(hideTimerRef.current);
      hideTimerRef.current = null;
    }
  }, []);

  const scheduleHide = useCallback(
    (delayMs: number) => {
      clearHideTimer();
      hideTimerRef.current = window.setTimeout(() => {
        setSyncState((s) => ({ ...s, visible: false }));
      }, delayMs);
    },
    [clearHideTimer]
  );

  const invalidateSyncQueries = useCallback(
    (repositoryId?: number) => {
      const keys: Array<readonly unknown[]> = [
        ['repositories'],
        ['repository-detail'],
        ['developer'],
        ['history'],
        ['repo-metrics'],
        ['team-overview'],
        ['rankings'],
        ['productivity'],
        ['bottlenecks'],
        ['me'],
        ['user-profile'],
      ];
      keys.forEach((queryKey) => {
        queryClient.invalidateQueries({ queryKey });
      });
      if (repositoryId) {
        queryClient.invalidateQueries({ queryKey: ['repository', repositoryId] });
        queryClient.invalidateQueries({ queryKey: ['repository-intelligence', repositoryId] });
      }
    },
    [queryClient]
  );

  const applyTerminalOnce = useCallback(
    (jobId: number | null, status: 'completed' | 'partial' | 'failed', step: string) => {
      if (jobId) {
        if (!invalidatedJobsRef.current.has(jobId)) {
          invalidatedJobsRef.current.add(jobId);
          if (status !== 'failed') {
            invalidateSyncQueries();
          }
        }
        if (useSyncStore.getState().activeJobId === jobId) {
          clearJob();
        }
      } else if (status !== 'failed') {
        invalidateSyncQueries();
      }

      setSyncState({
        visible: true,
        jobId,
        progress: 100,
        step,
        status,
      });
      scheduleHide(status === 'failed' ? 8000 : 5000);
    },
    [clearJob, invalidateSyncQueries, scheduleHide]
  );

  const applyJobSnapshot = useCallback(
    (job: SyncJobStatus) => {
      if (job.status === 'idle' || job.job_id === 0) return;

      if (job.status === 'queued' || job.status === 'running') {
        clearHideTimer();
        setSyncState((prev) => {
          const sameJob = prev.jobId === job.job_id;
          const nextProgress = Math.max(sameJob ? prev.progress : 0, job.progress || 5);
          return {
            visible: true,
            jobId: job.job_id,
            progress: nextProgress,
            step: job.step || prev.step || 'Syncing GitHub repositories...',
            status: 'running',
          };
        });
      } else if (job.status === 'completed' || job.status === 'partial') {
        applyTerminalOnce(
          job.job_id,
          job.status,
          job.step || 'Sync completed successfully!'
        );
      } else if (job.status === 'failed') {
        applyTerminalOnce(
          job.job_id,
          'failed',
          job.step || `Sync failed: ${job.error || 'Unknown error'}`
        );
      }
    },
    [applyTerminalOnce, clearHideTimer]
  );

  // Resume watching an active job after page reload or navigation
  useEffect(() => {
    let cancelled = false;
    getLatestSyncJob()
      .then((latest) => {
        if (cancelled || !latest) return;
        if (latest.status === 'queued' || latest.status === 'running') {
          startJob(latest.job_id);
          applyJobSnapshot(latest);
        }
      })
      .catch(() => {
        // Ignore when offline or unauthenticated
      });
    return () => {
      cancelled = true;
    };
  }, [applyJobSnapshot, startJob]);

  // Poll SyncJob status while activeJobId is running so UI never freezes if WebSocket drops
  useEffect(() => {
    if (!activeJobId) return;

    clearHideTimer();
    setSyncState((prev) => {
      if (prev.jobId === activeJobId && prev.visible) return prev;
      return {
        visible: true,
        jobId: activeJobId,
        progress: 5,
        step: 'Starting GitHub synchronization...',
        status: 'running',
      };
    });

    let stopped = false;
    const poll = async () => {
      if (stopped) return;
      try {
        const snapshot = await getSyncJobStatus(activeJobId);
        if (stopped) return;
        applyJobSnapshot(snapshot);
      } catch {
        // Ignore transient network errors; WebSocket or next poll will recover
      }
    };

    poll();
    const intervalId = window.setInterval(poll, 2500);
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        poll();
      }
    };
    document.addEventListener('visibilitychange', onVisibilityChange);

    return () => {
      stopped = true;
      window.clearInterval(intervalId);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [activeJobId, applyJobSnapshot, clearHideTimer]);

  // Handle instant WebSocket events
  useEffect(() => {
    if (!lastEvent) return;

    if (lastEvent.event === 'repository_updated') {
      invalidateSyncQueries(lastEvent.data?.repository_id);
      return;
    }

    const eventJobId = typeof lastEvent.data?.job_id === 'number' ? lastEvent.data.job_id : null;

    if (lastEvent.event === 'sync_progress') {
      clearHideTimer();
      const incomingProgress = Number(lastEvent.data?.progress ?? 10);
      const incomingStep = lastEvent.data?.step || 'Syncing GitHub repositories...';
      setSyncState((prev) => {
        if (prev.jobId && eventJobId && eventJobId < prev.jobId) {
          return prev;
        }
        const sameJob = prev.jobId === eventJobId;
        return {
          visible: true,
          jobId: eventJobId ?? prev.jobId,
          progress: Math.max(sameJob ? prev.progress : 0, incomingProgress),
          step: incomingStep,
          status: 'running',
        };
      });
    } else if (lastEvent.event === 'sync_completed') {
      const failedCount = Number(lastEvent.data?.failed_count || 0);
      applyTerminalOnce(
        eventJobId,
        failedCount > 0 ? 'partial' : 'completed',
        lastEvent.data?.message || 'Sync completed successfully!'
      );
    } else if (lastEvent.event === 'sync_failed') {
      applyTerminalOnce(
        eventJobId,
        'failed',
        `Sync failed: ${lastEvent.data?.error || 'Unknown error'}`
      );
    }
  }, [applyTerminalOnce, clearHideTimer, invalidateSyncQueries, lastEvent]);

  useEffect(() => () => clearHideTimer(), [clearHideTimer]);

  if (!syncState.visible) return null;

  return (
    <div className="fixed bottom-6 right-6 z-50 w-96 rounded-xl border border-slate-200 bg-white/95 text-slate-900 dark:border-slate-700/80 dark:bg-slate-900/95 dark:text-slate-100 p-4 shadow-2xl backdrop-blur-md transition-all animate-in fade-in slide-in-from-bottom-4">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          {syncState.status === 'running' && (
            <span className="relative flex h-3 w-3 shrink-0">
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-blue-400 opacity-75"></span>
              <span className="relative inline-flex h-3 w-3 rounded-full bg-blue-500"></span>
            </span>
          )}
          {(syncState.status === 'completed' || syncState.status === 'partial') && (
            <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-emerald-100 text-emerald-600 dark:bg-emerald-500/20 dark:text-emerald-400 text-xs font-bold">
              ✓
            </span>
          )}
          {syncState.status === 'failed' && (
            <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-rose-100 text-rose-600 dark:bg-rose-500/20 dark:text-rose-400 text-xs font-bold">
              ✕
            </span>
          )}
          <span className="text-sm font-semibold text-slate-900 dark:text-slate-200 truncate">
            {syncState.status === 'running' && 'Live Synchronization'}
            {syncState.status === 'completed' && 'Synchronization Complete'}
            {syncState.status === 'partial' && 'Synchronization Partially Complete'}
            {syncState.status === 'failed' && 'Synchronization Failed'}
          </span>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <span className="text-xs font-mono text-slate-500 dark:text-slate-400">{syncState.progress}%</span>
          <button
            type="button"
            onClick={() => {
              clearHideTimer();
              setSyncState((s) => ({ ...s, visible: false }));
            }}
            className="text-slate-400 hover:text-slate-700 dark:text-slate-500 dark:hover:text-slate-200 text-xs px-1 cursor-pointer"
            title="Dismiss"
          >
            ✕
          </button>
        </div>
      </div>

      <p className="mt-2 text-xs text-slate-600 dark:text-slate-300 line-clamp-2">{syncState.step}</p>

      <div className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
        <div
          className={`h-full transition-all duration-500 ease-out rounded-full ${
            syncState.status === 'completed'
              ? 'bg-emerald-500'
              : syncState.status === 'failed'
              ? 'bg-rose-500'
              : 'bg-blue-500'
          }`}
          style={{ width: `${syncState.progress}%` }}
        />
      </div>
    </div>
  );
}
