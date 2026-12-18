"""TCP listeners: one per enabled instrument (ASTM E1381 or HL7 MLLP)."""
from __future__ import annotations

import asyncio
import logging
from typing import Callable

from . import audit
from .db import Database
from .parsers import astm, hl7
from .service import QCService

log = logging.getLogger("qcint.listeners")

IDLE_TIMEOUT = 120      # seconds without data before a connection is dropped
SAMPLE_BYTES = 2000     # how much of an unrecognised stream to keep for diagnosis


class ListenerManager:
    def __init__(self, db: Database, service: QCService, bind_host: str = "0.0.0.0"):
        self.db = db
        self.service = service
        self.bind_host = bind_host
        self._servers: dict[int, tuple[asyncio.AbstractServer, int, str]] = {}   # instrument_id -> (server, port, proto)
        self._conns: dict[int, set[asyncio.StreamWriter]] = {}                  # live connections per instrument
        self._errors: dict[int, str] = {}                                       # instrument_id -> why it cannot listen

    async def _shutdown(self, iid: int, server: asyncio.AbstractServer) -> None:
        """Stop accepting and drop live connections (wait_closed() otherwise waits for them to end)."""
        server.close()
        for w in list(self._conns.get(iid, ())):
            w.close()
        try:
            await asyncio.wait_for(server.wait_closed(), 5)
        except asyncio.TimeoutError:
            log.warning("listener for instrument %s did not close cleanly", iid)

    # ---------------------------------------------------------------- control
    async def sync(self) -> None:
        """Make running listeners match the instruments table."""
        wanted = {r["id"]: r for r in self.db.query("SELECT * FROM instruments WHERE enabled = 1")}
        for iid in list(self._servers):
            server, port, proto = self._servers[iid]
            row = wanted.get(iid)
            if row is None or row["port"] != port or row["protocol"] != proto:
                await self._shutdown(iid, server)
                del self._servers[iid]
        for iid in list(self._errors):
            if iid not in wanted:
                del self._errors[iid]
        for iid, row in wanted.items():
            if iid in self._servers:
                continue
            try:
                server = await asyncio.start_server(
                    lambda r, w, i=iid: self._handle(r, w, i), self.bind_host, row["port"]
                )
            except OSError as exc:
                log.error("cannot listen for %s on port %s: %s", row["code"], row["port"], exc)
                self._errors[iid] = (f"port {row['port']} could not be opened - it is probably in use by another "
                                     "program. Choose a different port.")
                continue
            self._errors.pop(iid, None)
            self._servers[iid] = (server, row["port"], row["protocol"])
            log.info("listening for %s (%s) on %s:%s", row["code"], row["protocol"], self.bind_host, row["port"])

    async def stop(self) -> None:
        for iid, (server, _, _) in list(self._servers.items()):
            await self._shutdown(iid, server)
        self._servers.clear()

    def is_listening(self, instrument_id: int) -> bool:
        return instrument_id in self._servers

    def listen_error(self, instrument_id: int) -> str:
        """Why an enabled instrument is not listening ('' when it is, or is disabled)."""
        return self._errors.get(instrument_id, "")

    # ------------------------------------------------------------ connections
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, instrument_id: int) -> None:
        peer = writer.get_extra_info("peername") or ("?", 0)
        addr = f"{peer[0]}:{peer[1]}"
        instrument = await asyncio.to_thread(self.db.one, "SELECT * FROM instruments WHERE id = ?", (instrument_id,))
        self._conns.setdefault(instrument_id, set()).add(writer)
        try:
            if not instrument or not instrument["enabled"]:
                return
            if instrument["allowed_host"] and instrument["allowed_host"] != peer[0]:
                log.warning("rejected connection from %s for %s (allowed host %s)", peer[0], instrument["code"], instrument["allowed_host"])
                await asyncio.to_thread(audit.log, self.db, "system", "connection.rejected", "instrument", instrument_id, f"from {peer[0]}")
                return
            if instrument["protocol"] == "ASTM":
                await self._serve_astm(reader, writer, instrument, addr)
            else:
                await self._serve_hl7(reader, writer, instrument, addr)
        except (asyncio.TimeoutError, ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception:
            log.exception("listener error for instrument %s", instrument_id)
        finally:
            self._conns.get(instrument_id, set()).discard(writer)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def _serve_astm(self, reader, writer, instrument: dict, addr: str) -> None:
        framer = astm.AstmFramer()
        sample = bytearray()          # first bytes received, kept for diagnosing bad framing
        try:
            await self._astm_loop(reader, writer, instrument, addr, framer, sample)
        finally:
            await self._report_unframed(instrument, bytes(sample), addr, framer.seen)

    async def _astm_loop(self, reader, writer, instrument: dict, addr: str, framer, sample: bytearray) -> None:
        texts: list[str] = []
        last_fn, last_text = -1, None
        while True:
            data = await asyncio.wait_for(reader.read(4096), IDLE_TIMEOUT)
            if not data:
                return
            if len(sample) < SAMPLE_BYTES:
                sample += data[:SAMPLE_BYTES - len(sample)]
            try:
                events = framer.feed(data)
            except ValueError:
                return
            for ev in events:
                if ev.kind == "enq":
                    texts.clear()
                    last_fn, last_text = -1, None
                    writer.write(bytes([astm.ACK]))
                elif ev.kind == "frame":
                    if not ev.checksum_ok:
                        writer.write(bytes([astm.NAK]))
                        continue
                    # A retransmission repeats the same frame number AND the same content. Comparing the
                    # number alone would drop real data from senders that number every frame "1".
                    if not (ev.frame_no == last_fn and ev.text == last_text):
                        texts.append(ev.text)
                    last_fn, last_text = ev.frame_no, ev.text
                    writer.write(bytes([astm.ACK]))
                elif ev.kind == "eot":
                    message, texts, last_fn, last_text = "".join(texts), [], -1, None
                    if message.strip():
                        await self._ingest(instrument, message, addr)
                await writer.drain()

    async def _serve_hl7(self, reader, writer, instrument: dict, addr: str) -> None:
        framer = hl7.MllpFramer()
        sample = bytearray()
        try:
            while True:
                data = await asyncio.wait_for(reader.read(4096), IDLE_TIMEOUT)
                if not data:
                    return
                if len(sample) < SAMPLE_BYTES:
                    sample += data[:SAMPLE_BYTES - len(sample)]
                try:
                    messages = framer.feed(data)
                except ValueError:
                    return
                for msg in messages:
                    try:
                        res = await self._ingest(instrument, msg, addr)
                        ok = res["ok"]
                        ack = hl7.build_ack(msg, "AA" if ok else "AR", "" if ok else "; ".join(res["errors"])[:60])
                    except Exception:
                        ack = hl7.build_ack(msg, "AE", "internal error")
                    writer.write(hl7.wrap(ack))
                    await writer.drain()
        finally:
            await self._report_unframed(instrument, bytes(sample), addr, framer.seen)

    async def _report_unframed(self, instrument: dict, sample: bytes, addr: str, framing_seen: bool) -> None:
        """Bytes arrived but never formed a valid ASTM/MLLP message: make that visible instead of silent."""
        if not sample or framing_seen:
            return
        log.warning("%s: received %d bytes from %s but no valid %s framing; first bytes: %r",
                    instrument["code"], len(sample), addr, instrument["protocol"], sample[:60])
        try:
            await asyncio.to_thread(self.service.record_unframed, instrument, sample, addr)
        except Exception:
            log.exception("could not record unframed data for %s", instrument["code"])

    async def _ingest(self, instrument: dict, payload: str, addr: str) -> dict:
        res = await asyncio.to_thread(self.service.ingest_message, instrument, payload, addr)
        log.info("%s: %s results, %s QC stored", instrument["code"], res["results"], res["qc_stored"])
        return res
