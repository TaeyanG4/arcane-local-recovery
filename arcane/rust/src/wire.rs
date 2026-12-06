//! ANSI MFC archive and TCP framing from the preserved 1.10.0 client.
use crate::{Error, Result};
use encoding_rs::EUC_KR;
use serde::Serialize;

pub const MAX_FRAME_SIZE: usize = 1024 * 1024;
pub const LOGIN: u32 = 0x200;

#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct Frame {
    pub marker: u8,
    pub payload: Vec<u8>,
}

pub fn frame(marker: u8, payload: &[u8]) -> Result<Vec<u8>> {
    if !matches!(marker, b'#' | b'%') || payload.is_empty() || payload.len() > MAX_FRAME_SIZE - 5 {
        return Err(Error("invalid frame header"));
    }
    let mut out = Vec::with_capacity(payload.len() + 5);
    out.push(marker);
    out.extend_from_slice(&((payload.len() + 5) as u32).to_le_bytes());
    out.extend_from_slice(payload);
    Ok(out)
}

/// Drain `next_frame` after each socket read. A valid prefix is delivered even
/// when a following coalesced frame is malformed, as in the Python reader.
#[derive(Default)]
pub struct FrameReader {
    buffer: Vec<u8>,
    start: usize,
}
impl FrameReader {
    pub fn push(&mut self, data: &[u8]) -> Result<()> {
        if self.pending_len().saturating_add(data.len()) > MAX_FRAME_SIZE + 65536 {
            return Err(Error("frame buffer limit exceeded"));
        }
        if self.start > 0 {
            self.buffer.drain(..self.start);
            self.start = 0;
        }
        self.buffer.extend_from_slice(data);
        Ok(())
    }
    pub fn pending_len(&self) -> usize {
        self.buffer.len() - self.start
    }
    pub fn next_frame(&mut self) -> Result<Option<Frame>> {
        let data = &self.buffer[self.start..];
        if data.is_empty() {
            return Ok(None);
        }
        if !matches!(data[0], b'#' | b'%') {
            return Err(Error("invalid frame marker"));
        }
        if data.len() < 5 {
            return Ok(None);
        }
        let size = u32::from_le_bytes(data[1..5].try_into().unwrap()) as usize;
        if !(6..=MAX_FRAME_SIZE).contains(&size) {
            return Err(Error("invalid frame size"));
        }
        if data.len() < size {
            return Ok(None);
        }
        let result = Frame {
            marker: data[0],
            payload: data[5..size].to_vec(),
        };
        self.start += size;
        if self.start == self.buffer.len() {
            self.buffer.clear();
            self.start = 0;
        }
        Ok(Some(result))
    }
}

pub struct Archive<'a> {
    data: &'a [u8],
    position: usize,
}
impl<'a> Archive<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, position: 0 }
    }
    pub fn read(&mut self, count: usize) -> Result<&'a [u8]> {
        let end = self
            .position
            .checked_add(count)
            .ok_or(Error("truncated archive"))?;
        let value = self
            .data
            .get(self.position..end)
            .ok_or(Error("truncated archive"))?;
        self.position = end;
        Ok(value)
    }
    pub fn byte(&mut self) -> Result<u8> {
        Ok(self.read(1)?[0])
    }
    pub fn word(&mut self) -> Result<u16> {
        Ok(u16::from_le_bytes(self.read(2)?.try_into().unwrap()))
    }
    pub fn dword(&mut self) -> Result<u32> {
        Ok(u32::from_le_bytes(self.read(4)?.try_into().unwrap()))
    }
    pub fn cstring_bytes(&mut self) -> Result<&'a [u8]> {
        let mut length = self.byte()? as usize;
        if length == 0xff {
            length = self.word()? as usize;
            if length == 0xfffe {
                return Err(Error("Unicode archive unsupported"));
            }
            if length == 0xffff {
                length = self.dword()? as usize;
            }
        }
        if length > 4096 {
            return Err(Error("archive field too long"));
        }
        self.read(length)
    }
    pub fn cstring(&mut self) -> Result<String> {
        decode_ansi(self.cstring_bytes()?)
    }
    pub fn finish(&self) -> Result<()> {
        if self.position == self.data.len() {
            Ok(())
        } else {
            Err(Error("unexpected trailing archive data"))
        }
    }
}

pub fn encode_ansi(text: &str) -> Result<Vec<u8>> {
    let (data, _, error) = EUC_KR.encode(text);
    if error {
        return Err(Error("text is not encodable as CP949"));
    }
    Ok(data.into_owned())
}
pub fn decode_ansi(raw: &[u8]) -> Result<String> {
    let (text, error) = EUC_KR.decode_without_bom_handling(raw);
    if error {
        return Err(Error("invalid CP949 encoding"));
    }
    Ok(text.into_owned())
}
pub fn cstring(text: &str) -> Result<Vec<u8>> {
    let raw = encode_ansi(text)?;
    if raw.len() > MAX_FRAME_SIZE - 12 {
        return Err(Error("archive output too long"));
    }
    let mut out = Vec::with_capacity(raw.len() + 7);
    if raw.len() < 0xff {
        out.push(raw.len() as u8);
    } else if raw.len() < 0xfffe {
        out.push(0xff);
        out.extend_from_slice(&(raw.len() as u16).to_le_bytes());
    } else {
        out.extend_from_slice(&[0xff; 3]);
        out.extend_from_slice(&(raw.len() as u32).to_le_bytes());
    }
    out.extend_from_slice(&raw);
    Ok(out)
}
pub fn parse_login(payload: &[u8]) -> Result<(&[u8], &[u8])> {
    let mut reader = Archive::new(payload);
    if reader.dword()? != LOGIN {
        return Err(Error("unexpected login opcode"));
    }
    let account = reader.cstring_bytes()?;
    let password = reader.cstring_bytes()?;
    reader.finish()?;
    Ok((account, password))
}
pub fn handshake(session_id: u32) -> Result<Vec<u8>> {
    let mut payload = vec![b'D'];
    payload.extend_from_slice(&session_id.to_le_bytes());
    frame(b'%', &payload)
}
pub fn status(text: &str) -> Result<Vec<u8>> {
    let mut payload = 0x1200u32.to_le_bytes().to_vec();
    payload.extend(cstring(text)?);
    frame(b'#', &payload)
}
