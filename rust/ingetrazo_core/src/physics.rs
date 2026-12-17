// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! Rigid bodies for the games engine (`core/physics.py`), on Rapier.
use pyo3::prelude::*;
use rapier3d::prelude::*;

#[pyclass]
pub struct PhysicsWorld {
    bodies: RigidBodySet,
}

#[pymethods]
impl PhysicsWorld {
    #[new]
    fn new() -> Self {
        Self { bodies: RigidBodySet::new() }
    }

    fn __len__(&self) -> usize {
        self.bodies.len()
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PhysicsWorld>()
}
