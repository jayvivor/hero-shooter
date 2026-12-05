//! Python's `random.Random`, reproduced exactly.
//!
//! The prototype's bots and spread come from `world.rng`, a Python Mersenne
//! Twister. To play the same round from the same seed, this kernel has to
//! draw the same numbers in the same order, so this is a faithful copy of the
//! generator and of the handful of methods the game uses (`random`,
//! `uniform`, `gauss`, `choice`), including how Python turns an integer or a
//! string seed into the generator's state.
use sha2::{Digest, Sha512};

const N: usize = 624;
const M: usize = 397;

#[derive(Clone)]
pub struct PyRandom {
    mt: [u32; N],
    index: usize,
    gauss_next: Option<f64>,
}

impl PyRandom {
    /// `random.Random(seed)` for an integer seed.
    pub fn from_int(seed: i64) -> Self {
        let mut n = seed.unsigned_abs();
        let mut key = Vec::new();
        if n == 0 {
            key.push(0u32);
        }
        while n > 0 {
            key.push((n & 0xFFFF_FFFF) as u32);
            n >>= 32;
        }
        Self::from_key(&key)
    }

    /// `random.Random(seed)` for a string seed (Python's seeding version 2:
    /// the text followed by its SHA-512 digest, read as one big number).
    pub fn from_str(seed: &str) -> Self {
        let mut bytes = seed.as_bytes().to_vec();
        bytes.extend_from_slice(&Sha512::digest(seed.as_bytes()));
        // big-endian number -> 32-bit words, least significant first
        let first = bytes.iter().position(|b| *b != 0).unwrap_or(bytes.len());
        let digits = &bytes[first..];
        let mut key = Vec::new();
        let mut end = digits.len();
        while end > 0 {
            let start = end.saturating_sub(4);
            let mut word = 0u32;
            for b in &digits[start..end] {
                word = (word << 8) | *b as u32;
            }
            key.push(word);
            end = start;
        }
        if key.is_empty() {
            key.push(0);
        }
        Self::from_key(&key)
    }

    /// A stand-in to swap with a real generator for a moment. Never drawn from.
    pub fn placeholder() -> Self {
        PyRandom { mt: [0; N], index: N, gauss_next: None }
    }

    fn from_key(key: &[u32]) -> Self {
        let mut r = PyRandom { mt: [0; N], index: N, gauss_next: None };
        r.init_genrand(19650218);
        let (mut i, mut j) = (1usize, 0usize);
        let mut k = N.max(key.len());
        while k > 0 {
            let prev = r.mt[i - 1];
            r.mt[i] = (r.mt[i] ^ (prev ^ (prev >> 30)).wrapping_mul(1664525))
                .wrapping_add(key[j])
                .wrapping_add(j as u32);
            i += 1;
            j += 1;
            if i >= N {
                r.mt[0] = r.mt[N - 1];
                i = 1;
            }
            if j >= key.len() {
                j = 0;
            }
            k -= 1;
        }
        k = N - 1;
        while k > 0 {
            let prev = r.mt[i - 1];
            r.mt[i] = (r.mt[i] ^ (prev ^ (prev >> 30)).wrapping_mul(1566083941)).wrapping_sub(i as u32);
            i += 1;
            if i >= N {
                r.mt[0] = r.mt[N - 1];
                i = 1;
            }
            k -= 1;
        }
        r.mt[0] = 0x8000_0000;
        r
    }

    fn init_genrand(&mut self, s: u32) {
        self.mt[0] = s;
        for i in 1..N {
            let prev = self.mt[i - 1];
            self.mt[i] = 1812433253u32.wrapping_mul(prev ^ (prev >> 30)).wrapping_add(i as u32);
        }
        self.index = N;
    }

    fn next_u32(&mut self) -> u32 {
        if self.index >= N {
            for kk in 0..N {
                let y = (self.mt[kk] & 0x8000_0000) | (self.mt[(kk + 1) % N] & 0x7FFF_FFFF);
                let mag = if y & 1 != 0 { 0x9908_B0DF } else { 0 };
                self.mt[kk] = self.mt[(kk + M) % N] ^ (y >> 1) ^ mag;
            }
            self.index = 0;
        }
        let mut y = self.mt[self.index];
        self.index += 1;
        y ^= y >> 11;
        y ^= (y << 7) & 0x9D2C_5680;
        y ^= (y << 15) & 0xEFC6_0000;
        y ^= y >> 18;
        y
    }

    /// `random()`: a float in [0, 1) with 53 bits.
    pub fn random(&mut self) -> f64 {
        let a = (self.next_u32() >> 5) as f64;
        let b = (self.next_u32() >> 6) as f64;
        (a * 67108864.0 + b) * (1.0 / 9007199254740992.0)
    }

    /// `uniform(a, b)`.
    pub fn uniform(&mut self, a: f64, b: f64) -> f64 {
        a + (b - a) * self.random()
    }

    /// `gauss(mu, sigma)`, including the spare value Python keeps for the next call.
    pub fn gauss(&mut self, mu: f64, sigma: f64) -> f64 {
        let z = match self.gauss_next.take() {
            Some(z) => z,
            None => {
                let x2pi = self.random() * (2.0 * std::f64::consts::PI);
                let g2rad = (-2.0 * (1.0 - self.random()).ln()).sqrt();
                self.gauss_next = Some(x2pi.sin() * g2rad);
                x2pi.cos() * g2rad
            }
        };
        mu + z * sigma
    }

    /// The index `choice()` would pick from a sequence of length `n`.
    pub fn choice_index(&mut self, n: usize) -> usize {
        let n = n as u32;
        let k = 32 - n.leading_zeros();
        loop {
            let r = self.next_u32() >> (32 - k);
            if r < n {
                return r as usize;
            }
        }
    }
}
