import { useEffect } from 'react';
import { useAppDispatch, useAppSelector } from '../redux/hooks';
import { clearSessionFinalize } from '../redux/slices/uiSlice';
import { finalizeSession } from '../services/api';
import { usePipelineGate } from './usePipelineGate';

export function useSessionFinalize() {
  const dispatch = useAppDispatch();
  const pendingSessionId = useAppSelector((s) => s.ui.finalizePendingSessionId);
  const isRecording = useAppSelector((s) => s.ui.isRecording);
  const segmentationStatus = useAppSelector((s) => s.ui.contentSegmentationStatus);
  const { audioBusy, videoBusy } = usePipelineGate();

  useEffect(() => {
    if (!pendingSessionId || isRecording || audioBusy || videoBusy || segmentationStatus === 'loading') return;
    dispatch(clearSessionFinalize());
    finalizeSession(pendingSessionId).catch((err) =>
      console.warn(`Could not finalize session ${pendingSessionId}:`, err),
    );
  }, [pendingSessionId, isRecording, audioBusy, videoBusy, segmentationStatus, dispatch]);
}
