# PHerc.1667 V4: bounded registration replay

This repository contains the exact tested implementation, a pinned upstream reference and a reproduction harness. It does not redistribute scan bodies, fit bodies, output arrays, wheels or native binaries. See [NOTICE](NOTICE.md) for attribution and licensing.

## What the code does

The existing published moving-to-fixed transform is applied to two 128³ regions of PHerc.1667. The test compares the unchanged upstream Python volreg path with an optimized V4 CPU resampler. Both read the same encoded CT inputs and produce the same lossless Float32 Zarr format. The V4 path is restricted to the tested geometry and supported x86-64 CPU instructions. It is not a general registration replacement.

## Results

The original six-pair test (20 December 2026) gave a median 3.2943× speedup. A fresh six-pair run (22 December) confirmed **3.2520×** speedup and **69.25% less elapsed process wall time** than unchanged upstream Python volreg. Peak resident memory in the fresh run fell from a median of 311.29 to 244.47 MiB. All 24 written arrays were independently reopened and each pair compared 4,194,304 identical Float32 values across two real CT windows; the output digests also matched the earlier run. The two results are separate runs of the same regions, not independent datasets.

The tests used original compressed inputs, fresh single-threaded CPU processes, balanced method order and the published r2 fit. Both arms include local input reads, verification, decode, registration, correlation, write and their own verification reopen. HTTP and independent verification reopen were outside the timed arms. The second run used a fresh staging directory and isolated Python environment; 13 wheel pins and 155 source/input pins matched. A separate minimal-source replay also passed. See [fresh timings](evidence/fresh-timing.csv), [summary](evidence/fresh-recheck-summary.json), and [historical timings](evidence/timing.csv). `python3 evidence/verify_fresh.py` and `python3 evidence/verify_timing.py` replay the recorded arithmetic only. They are not new physical experiments.

The Vesuvius team demonstrated the value of mapping previously traced PHerc.1667 surfaces into higher-resolution scans for re-unwrapping ([case study](https://scrollprize.substack.com/p/finallyletters-in-scroll-4)). Faster output-compatible resampling may reduce the cost of repeated aligned-region exports. This implementation was not used in that published case study. The measurements do not establish whole-scroll speed, cold-network performance, improvement over the native C++ implementation, community adoption, or a new text reading.

## Replay in a fresh directory

1. Use Linux x86-64 with AVX512F/FMA, GCC 14.2.0, libseccomp and Python 3.12.16. Use a dedicated environment. Install the exact dependency versions below; consult the 13 wheel pins in `dependency-versions-sha256.json`. The base Python environment in the verified test supplied NumPy, SciPy, Pillow and JSONSchema. The NumPy OpenBLAS library must match SHA-256 `ee2039cf13a45e1e89f04d0cea9585657d93ffaa425594e1935161013fdf4e12`; a different build is not an exact reproduction. No historical binary is required; the script builds the tested source.

   ```sh
   python3.12 -m venv .venv
   . .venv/bin/activate
   python -m pip install numpy==2.3.5 scipy==1.17.0 Pillow==13.0.0 jsonschema==4.26.0 zarr==2.18.7 numcodecs==0.15.1 vc-delta3d==0.3.2 scikit-image==0.26.0 fsspec==2026.9.0 imageio==2.38.2 lazy-loader==0.6 networkx==3.7 tifffile==2026.12.12 asciitree==1.0.0 deprecated==3.0.1 fasteners==0.20 wrapt==2.5.2
   ```

   Installation from a public package index is optional and not part of the measured replay. Check distribution identities first; the listed versions are not a complete transitive lock.

2. Stage exact data from a directory containing the pinned `remote-workflow` subtree, or explicitly fetch authorized public inputs from the official S3 data repository. The direct fetch route checks URLs, ranges, byte counts and hashes and fails on mismatch; it was not exercised in this final offline recheck. The local-input route was tested.

   ```sh
   python -B prepare_inputs.py --local /path/to/authorized-local-inputs
   # OR, only if authorized and the source is available:
   python -B prepare_inputs.py --fetch
   ```

3. Reproduce the output comparison. This invokes the pinned baseline and V4, rejects unexpected input, locks to one available CPU, blocks network syscalls, independently reopens Zarr outputs, then compares values and correlation results. A fresh copy of the source tree is required for a repeat; the script refuses to overwrite output. Use only these exact data pins.

   ```sh
   OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 python -B replay_check.py
   ```

   Expected: four arrays reopened, 4,194,304 identical Float32 values and the two output SHA-256 values in `verified-benchmark.json`. The command does not claim another speed measurement. It was executed successfully on 22 December 2026 after the six-pair recheck. All candidate code is unchanged for the benchmark; the preparation and replay scripts were added for usability.

## Attribution and scope

Reference: ScrollPrize/villa commit `728f25be9a086c530cfaed82836b3da0036dc1db`, official volume-registration modules, MIT notice in `stage/stretch/VILLA-LICENSE`. Codec: VC-Delta3D 0.3.2, MIT; it is an external dependency, not included. Data: official [PHerc1667 data catalogue](https://scrollprize.org/data_browser/PHerc1667), cite the specific scan and transform sources following [the data citation guide](https://scrollprize.org/data#how-to-cite). Data are not licensed by the candidate code's eventual license. See [NOTICE](NOTICE.md) for the scope of the contribution license and attribution. No guarantee of whole-scroll performance, a new reading, other hardware, or community adoption.
