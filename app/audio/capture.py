"""
Captura contínua de áudio do dispositivo de sistema selecionado.

Roda em thread separada para não bloquear a UI.
A cada CHUNK_DURATION segundos, chama on_chunk(audio_bytes).
"""

import base64
import queue
import threading
from typing import Callable

import numpy as np
import sounddevice as sd

from app.config import BLOCKSIZE, CHANNELS, CHUNK_DURATION, SAMPLE_RATE


class AudioCapture:
    def __init__(self, device_index: int, on_chunk: Callable[[bytes], None]):
        """
        device_index : índice retornado pelo device_detector
        on_chunk     : callback chamado com o áudio em bytes (WAV raw PCM float32)
                       já pronto para enviar ao backend em base64
        """
        self.device_index = device_index
        self.on_chunk = on_chunk

        self._queue: queue.Queue = queue.Queue()
        self._buffer: list[np.ndarray] = []
        self._chunk_samples = SAMPLE_RATE * CHUNK_DURATION

        self._stream: sd.InputStream | None = None
        self._running = False
        self._thread: threading.Thread | None = None

    # ── Controle ──────────────────────────────────────────────────────────────

    def start(self):
        """Inicia a captura de áudio. Pode ser chamado mais de uma vez após stop()."""
        if self._running:
            return
        self._running = True
        self._buffer.clear()

        self._stream = sd.InputStream(
            device=self.device_index,
            samplerate=SAMPLE_RATE,
            channels=CHANNELS,
            dtype="float32",
            blocksize=BLOCKSIZE,
            callback=self._sd_callback,
        )
        self._stream.start()

        self._thread = threading.Thread(target=self._process_loop, daemon=True)
        self._thread.start()

    def stop(self):
        """Para a captura de forma limpa."""
        self._running = False
        if self._stream:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    @property
    def is_running(self) -> bool:
        return self._running

    # ── Internals ─────────────────────────────────────────────────────────────

    def _sd_callback(self, indata: np.ndarray, frames: int, time, status):
        """
        Chamado pelo sounddevice a cada blocksize frames.
        Apenas enfileira os dados — processamento real acontece em _process_loop.
        """
        if status:
            # status pode indicar overflow ou underflow — logamos mas não quebramos
            print(f"[AudioCapture] status: {status}")
        self._queue.put(indata.copy())

    def _process_loop(self):
        """
        Consome a fila de chunks de áudio.
        Quando acumula CHUNK_DURATION segundos, codifica em base64 e chama on_chunk.
        """
        while self._running:
            try:
                block = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue

            # Mono: se o dispositivo capturou 2 canais, faz mix para 1
            if block.ndim > 1 and block.shape[1] > 1:
                block = block.mean(axis=1, keepdims=True)

            self._buffer.append(block)
            total_samples = sum(b.shape[0] for b in self._buffer)

            if total_samples >= self._chunk_samples:
                audio = np.concatenate(self._buffer, axis=0)
                # Pega exatamente chunk_samples e descarta o excedente
                chunk = audio[: self._chunk_samples].flatten()
                self._buffer = []

                # Converte para bytes e codifica em base64 para o backend
                audio_bytes = chunk.astype(np.float32).tobytes()
                audio_b64 = base64.b64encode(audio_bytes).decode("utf-8")
                try:
                    self.on_chunk(audio_b64)
                except Exception as e:
                    print(f"[AudioCapture] Erro no callback: {e}")
