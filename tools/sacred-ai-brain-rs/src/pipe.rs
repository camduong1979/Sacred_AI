use std::io;
use std::sync::Arc;

use anyhow::{Context, Result, bail};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, ReadHalf, WriteHalf};
use tokio::net::windows::named_pipe::{NamedPipeServer, PipeMode, ServerOptions};
use tokio::sync::Mutex;

use crate::protocol::{InboundMessage, OutboundMessage};

pub const BUFFER_SIZE: u32 = 65536;

/// Create a Windows Named Pipe server instance matching `gear.pipe` byte framing.
pub fn create_pipe_server(pipe_name: &str) -> io::Result<NamedPipeServer> {
    ServerOptions::new()
        .pipe_mode(PipeMode::Byte)
        .max_instances(1)
        .in_buffer_size(BUFFER_SIZE)
        .out_buffer_size(BUFFER_SIZE)
        .create(pipe_name)
}

/// Read one 16-bit LE length-prefixed UTF-8 JSON frame from any async reader.
pub async fn read_frame<R: AsyncRead + Unpin>(reader: &mut R) -> io::Result<Option<InboundMessage>> {
    let mut header = [0u8; 2];
    reader.read_exact(&mut header).await?;
    let len = u16::from_le_bytes(header) as usize;
    if len == 0 {
        return Ok(None);
    }
    let mut payload = vec![0u8; len];
    reader.read_exact(&mut payload).await?;
    let msg = InboundMessage::from_json_bytes(&payload)
        .map_err(|err| io::Error::new(io::ErrorKind::InvalidData, err))?;
    Ok(Some(msg))
}

/// Write one 16-bit LE length-prefixed UTF-8 JSON frame to any async writer.
pub async fn write_frame_raw<W: AsyncWrite + Unpin>(
    writer: &mut W,
    msg: &OutboundMessage,
) -> Result<()> {
    let body = serde_json::to_vec(msg).context("serialize outbound message")?;
    if body.len() > u16::MAX as usize {
        bail!(
            "Payload too large for 16-bit framing: {} bytes",
            body.len()
        );
    }
    let len_bytes = (body.len() as u16).to_le_bytes();
    let mut frame = Vec::with_capacity(2 + body.len());
    frame.extend_from_slice(&len_bytes);
    frame.extend_from_slice(&body);
    writer.write_all(&frame).await?;
    writer.flush().await?;
    Ok(())
}

/// Shared thread-safe handle for sending outbound frames on the active pipe connection.
#[derive(Clone)]
pub struct PipeWriter {
    inner: Arc<Mutex<WriteHalf<NamedPipeServer>>>,
}

impl PipeWriter {
    pub fn split_pipe(pipe: NamedPipeServer) -> (ReadHalf<NamedPipeServer>, Self) {
        let (read_half, write_half) = tokio::io::split(pipe);
        (
            read_half,
            Self {
                inner: Arc::new(Mutex::new(write_half)),
            },
        )
    }

    pub async fn send(&self, msg: &OutboundMessage) -> Result<()> {
        let mut guard = self.inner.lock().await;
        write_frame_raw(&mut *guard, msg).await
    }
}

/// Return true if the I/O error represents a normal Windows Named Pipe disconnect.
pub fn is_disconnect_error(err: &io::Error) -> bool {
    matches!(
        err.kind(),
        io::ErrorKind::UnexpectedEof | io::ErrorKind::BrokenPipe | io::ErrorKind::ConnectionReset
    ) || matches!(err.raw_os_error(), Some(109 | 232))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::TacticalCommand;

    #[tokio::test]
    async fn roundtrip_16bit_le_framing() {
        let (mut client, mut server) = tokio::io::duplex(4096);
        let cmd = OutboundMessage::Command(TacticalCommand::hold(42, 1.0, "Standby (IDLE)"));
        write_frame_raw(&mut server, &cmd).await.unwrap();

        let mut hdr = [0u8; 2];
        client.read_exact(&mut hdr).await.unwrap();
        let len = u16::from_le_bytes(hdr) as usize;
        let mut body = vec![0u8; len];
        client.read_exact(&mut body).await.unwrap();
        let parsed: TacticalCommand = serde_json::from_slice(&body).unwrap();
        assert_eq!(parsed.seq, 42);
        assert_eq!(parsed.action, "hold");
        assert_eq!(parsed.reason, "Standby (IDLE)");
    }
}
