// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! The union outline of `core/cap_rebuild.py`: `_union_outline`, `_region_test_point`, donors.
//!
//! A "plan" kernel: it does the arithmetic on flat arrays and returns a plan
//! (indices and coordinates); Python keeps the order of the steps and applies
//! the plan to the objects that already exist. It may abstain by returning
//! None — the Python twin then runs untouched. Shared helpers and Python's
//! own arithmetic (hypot, sum, round, atan2) live in `crate::plane2d`; the
//! Python side asks for a kernel with `core.topo_native.kernel("outline", name)`.

use pyo3::prelude::*;

#[allow(unused_imports)]
use crate::plane2d;

/// Add this family's functions here (names start with `outline_`).
pub fn register(_m: &Bound<'_, PyModule>) -> PyResult<()> {
    Ok(())
}
