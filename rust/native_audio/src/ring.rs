//! One producer and one consumer. Publish whole blocks with release stores;
//! acquire the opposite cursor before accessing the slots it released.
use std::cell::UnsafeCell;
use std::ptr;
use std::sync::atomic::{AtomicUsize, Ordering};

pub(crate) struct SpscSampleRing {
    // Each slot has its own ownership. Never create a mutable reference over
    // the entire buffer while the other thread is reading a disjoint range.
    buffer: Box<[UnsafeCell<f32>]>,
    read: AtomicUsize,
    write: AtomicUsize,
}

// Only the single producer/consumer operations below access the cells.
unsafe impl Sync for SpscSampleRing {}

pub(crate) enum Read {
    Exact,
    PadSilence,
}

impl SpscSampleRing {
    pub(crate) fn new(capacity: usize) -> Self {
        assert!(capacity > 0);
        Self {
            buffer: (0..capacity).map(|_| UnsafeCell::new(0.0)).collect(),
            read: AtomicUsize::new(0),
            write: AtomicUsize::new(0),
        }
    }

    pub(crate) fn available(&self) -> usize {
        let read = self.read.load(Ordering::Acquire);
        self.write.load(Ordering::Acquire).wrapping_sub(read)
    }

    /// Safety: only the producer may call this, with no concurrent push.
    pub(crate) unsafe fn push(&self, input: &[f32]) -> bool {
        let write = self.write.load(Ordering::Relaxed);
        let used = write.wrapping_sub(self.read.load(Ordering::Acquire));
        if input.len() > self.buffer.len() - used {
            return false;
        }
        let start = write % self.buffer.len();
        let first = input.len().min(self.buffer.len() - start);
        let dst = self.buffer.as_ptr().cast::<f32>().cast_mut();
        ptr::copy_nonoverlapping(input.as_ptr(), dst.add(start), first);
        if first < input.len() {
            ptr::copy_nonoverlapping(input.as_ptr().add(first), dst, input.len() - first);
        }
        self.write
            .store(write.wrapping_add(input.len()), Ordering::Release);
        true
    }

    /// Discard stale audio and read from the same snapshot. Returns (read, discarded).
    /// Safety: only the consumer may call this, with no concurrent pop.
    pub(crate) unsafe fn pop(&self, output: &mut [f32], keep: usize, mode: Read) -> (usize, usize) {
        let read = self.read.load(Ordering::Relaxed);
        let queued = self.write.load(Ordering::Acquire).wrapping_sub(read);
        let stale = queued.saturating_sub(keep);
        let count = output.len().min(queued - stale);
        if count < output.len() {
            match mode {
                Read::Exact => return (0, 0),
                Read::PadSilence => output[count..].fill(0.0),
            }
        }
        if count > 0 {
            let cursor = read.wrapping_add(stale);
            let start = cursor % self.buffer.len();
            let first = count.min(self.buffer.len() - start);
            let src = self.buffer.as_ptr().cast::<f32>();
            ptr::copy_nonoverlapping(src.add(start), output.as_mut_ptr(), first);
            if first < count {
                ptr::copy_nonoverlapping(src, output.as_mut_ptr().add(first), count - first);
            }
            self.read
                .store(cursor.wrapping_add(count), Ordering::Release);
        }
        (count, stale)
    }
}

#[test]
fn wrapped_blocks_and_partial_reads() {
    let ring = SpscSampleRing::new(5);
    let mut out = [0.0; 3];
    unsafe {
        assert!(ring.push(&[1., 2., 3., 4.]));
        assert!(!ring.push(&[5., 6.]));
        assert_eq!(ring.pop(&mut out, 5, Read::Exact), (3, 0));
        assert_eq!(out, [1., 2., 3.]);
        assert_eq!(ring.pop(&mut out, 5, Read::Exact), (0, 0));
        assert_eq!(out, [1., 2., 3.]);
        assert!(ring.push(&[5., 6., 7., 8.]));
        assert_eq!(ring.pop(&mut out, 4, Read::Exact), (3, 1));
        assert_eq!(out, [5., 6., 7.]);
        assert_eq!(ring.pop(&mut out, 4, Read::PadSilence), (1, 0));
        assert_eq!(out, [8., 0., 0.]);
        assert_eq!(ring.available(), 0);
    }
}

#[test]
fn concurrent_capture_preserves_sample_order() {
    let ring = SpscSampleRing::new(960 * 8);
    let input: Vec<_> = (0..960 * 500).map(|i| i as f32).collect();
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
    std::thread::scope(|scope| {
        scope.spawn(|| {
            for chunk in input.chunks(137) {
                while !unsafe { ring.push(chunk) } {
                    assert!(std::time::Instant::now() < deadline);
                    std::thread::yield_now();
                }
            }
        });
        for expected in input.chunks(960) {
            let mut output = [0.; 960];
            while unsafe { ring.pop(&mut output, 960 * 8, Read::Exact) }.0 == 0 {
                assert!(std::time::Instant::now() < deadline);
                std::thread::yield_now();
            }
            assert_eq!(output, expected);
        }
    });
}
