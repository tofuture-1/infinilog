//! Stateless scanners. The caller retains the incomplete suffix between reads.
//! All offsets are byte offsets. Output lengths are checked before writing.
use std::slice;

#[no_mangle]
pub unsafe extern "C" fn justfloat_v1(ptr: *const u8, len: usize, channels: usize,
    spans: *mut usize, capacity: usize, stats: *mut usize) -> bool {
    if ptr.is_null() || spans.is_null() || stats.is_null() || len > 2_000_000 { return false; }
    let bytes = slice::from_raw_parts(ptr, len);
    let (mut start, mut pos, mut count, mut invalid) = (0, 0, 0, 0);
    while pos + 4 <= len {
        if bytes[pos..pos+4] != [0, 0, 128, 127] {
            pos += 1;
            continue;
        }
        let frame = &bytes[start..pos];
        if !frame.is_empty() && frame.len() % 4 == 0 && frame.len()/4 <= channels &&
            frame.chunks_exact(4).all(|b| {
                let v = f32::from_le_bytes([b[0],b[1],b[2],b[3]]);
                v.is_finite() && (v.abs() as f64) <= 1e12
            }) {
            if count >= capacity { return false; }
            *spans.add(2*count) = start;
            *spans.add(2*count+1) = frame.len()/4;
            count += 1;
        } else {
            invalid += 1;
        }
        pos += 4;
        start = pos;
    }
    *stats = start;
    *stats.add(1) = count;
    *stats.add(2) = invalid;
    true
}

#[no_mangle]
pub unsafe extern "C" fn firewater_v1(ptr: *const u8, len: usize, channels: usize,
    data: *mut f32, capacity: usize, widths: *mut usize, rows: usize) -> bool {
    if ptr.is_null() || data.is_null() || widths.is_null() || len > 2_000_000 || channels == 0 {
        return false;
    }
    let bytes = slice::from_raw_parts(ptr, len);
    if !bytes.is_ascii() { return false; }
    let mut cursor = 0;
    let mut row = 0;
    for line in bytes.split_inclusive(|&b| b == b'\n') {
        if row >= rows { return false; }
        let mut width = 0;
        for part in line.split(|b| matches!(b, b',' | b';' | b' ' | 9..=13)) {
            if part.is_empty() { continue; }
            let token = part.rsplit(|&b| b == b':').next().unwrap_or_default();
            let Ok(text) = std::str::from_utf8(token) else { return false; };
            let Ok(value) = text.parse::<f64>() else { return false; };
            if cursor >= capacity { return false; }
            *data.add(cursor) = value as f32;
            cursor += 1;
            width += 1;
            if width >= channels { break; }
        }
        *widths.add(row) = width;
        row += 1;
    }
    row == rows
}
