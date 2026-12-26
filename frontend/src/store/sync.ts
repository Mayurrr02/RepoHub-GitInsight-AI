import { create } from 'zustand';

type SyncStore = {
  activeJobId: number | null;
  startJob: (jobId: number) => void;
  clearJob: () => void;
};

export const useSyncStore = create<SyncStore>((set) => ({
  activeJobId: null,
  startJob: (jobId) => set({ activeJobId: jobId }),
  clearJob: () => set({ activeJobId: null }),
}));
