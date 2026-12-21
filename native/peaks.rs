//! Caller supplies aligned contiguous float32 data and a disjoint index buffer.
//! The Python caller falls back to NumPy for non-finite input.
mod acquisition;

#[no_mangle]
pub unsafe extern "C" fn peaks_v1(data: *const f32, rows: usize, n: usize, step: usize,
                                 out: *mut usize, count: usize) -> bool {
    if data.is_null() || out.is_null() || n < 3 || step == 0 || rows == 0 { return false; }
    let width = 2 + 2 * (n - 2).div_ceil(step);
    if rows.checked_mul(width) != Some(count) { return false; }
    let input = std::slice::from_raw_parts(data, rows*n);
    let result = std::slice::from_raw_parts_mut(out, count);
    for (row, dst) in input.chunks_exact(n).zip(result.chunks_exact_mut(width)) {
        dst[0] = 0;
        dst[width-1] = n-1;
        for (i, bucket) in row[1..n-1].chunks(step).enumerate() {
            let (mut lo, mut hi) = (0,0);
            let mut min = bucket[0];
            let mut max = min;
            for (j, &v) in bucket.iter().enumerate() {
                if v < min { min=v; lo=j; }
                if v > max { max=v; hi=j; }
            }
            let base = 1 + i*step;
            dst[1+i*2] = base + lo.min(hi);
            dst[2+i*2] = base + lo.max(hi);
        }
    }
    true
}
