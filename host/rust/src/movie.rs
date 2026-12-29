//! `"C64M"` REU movie format builder (matches `c64/src/reu.inc` and `host/python/movie.py`).

use crate::canvas::{C64BitmapFrame, CanvasMode};

pub const MOVIE_MAGIC: &[u8; 4] = b"C64M";
pub const MOVIE_VERSION: u8 = 1;
pub const HEADER_SIZE: usize = 256;
pub const FRAME_SIZE: usize = 10_240; // $2800 (40 pages)
pub const MAX_AUDIO_BYTES: usize = 220;

pub fn build_movie_header(
    mode: CanvasMode,
    vblanks_per_frame: u8,
    audio_bytes_per_frame: u8,
    frame_count: u16,
    audio_timer_reload: u16,
) -> [u8; HEADER_SIZE] {
    let mut hdr = [0u8; HEADER_SIZE];
    hdr[0..4].copy_from_slice(MOVIE_MAGIC);
    hdr[4] = MOVIE_VERSION;
    hdr[5] = if mode == CanvasMode::Koala { 0 } else { 1 };
    hdr[6] = vblanks_per_frame;
    hdr[7] = audio_bytes_per_frame;
    hdr[8..10].copy_from_slice(&frame_count.to_le_bytes());
    hdr[10..12].copy_from_slice(&audio_timer_reload.to_le_bytes());
    hdr
}

pub fn pack_movie_frame(bmp: &C64BitmapFrame, audio_packed: &[u8]) -> [u8; FRAME_SIZE] {
    let mut out = [0u8; FRAME_SIZE];
    out[0x0000..0x1F40].copy_from_slice(&bmp.bitmap);
    out[0x1F40..0x2328].copy_from_slice(&bmp.screen);
    if bmp.mode == CanvasMode::Koala {
        if let Some(col) = &bmp.color_ram {
            out[0x2328..0x2710].copy_from_slice(col);
        }
        out[0x2710] = bmp.bg_color & 0x0F;
    }
    let alen = audio_packed.len().min(MAX_AUDIO_BYTES);
    out[0x2712] = alen as u8;
    out[0x2713..0x2713 + alen].copy_from_slice(&audio_packed[..alen]);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_movie_header_layout() {
        let hdr = build_movie_header(CanvasMode::Koala, 2, 60, 180, 284);
        assert_eq!(&hdr[0..4], b"C64M");
        assert_eq!(hdr[4], 1);
        assert_eq!(hdr[5], 0);
        assert_eq!(hdr[6], 2);
        assert_eq!(hdr[7], 60);
        assert_eq!(u16::from_le_bytes([hdr[8], hdr[9]]), 180);
        assert_eq!(u16::from_le_bytes([hdr[10], hdr[11]]), 284);
    }
}
