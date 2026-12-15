use pyo3::exceptions::{PyBufferError, PyValueError};
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyMemoryView};
use std::ffi::c_int;
use std::sync::Arc;

#[pyclass(frozen)]
struct Pin {
    pixels: Arc<Vec<u8>>,
}

#[pymethods]
impl Pin {
    unsafe fn __getbuffer__(
        slf: Bound<'_, Self>,
        view: *mut ffi::Py_buffer,
        flags: c_int,
    ) -> PyResult<()> {
        if view.is_null() {
            return Err(PyBufferError::new_err("Missing buffer view"));
        }
        let data = &slf.get().pixels;
        // FillInfo retains the exporter. Its Arc prevents mutation until the last view is released.
        let status = unsafe {
            ffi::PyBuffer_FillInfo(
                view,
                slf.as_ptr(),
                data.as_ptr().cast_mut().cast(),
                data.len() as isize,
                1,
                flags,
            )
        };
        if status < 0 {
            return Err(PyErr::fetch(slf.py()));
        }
        Ok(())
    }
}

#[pyclass]
struct Pool {
    slots: Vec<Arc<Vec<u8>>>,
    order: Vec<usize>,
    latest: Option<usize>,
    writing: Option<usize>,
}

#[pymethods]
impl Pool {
    #[new]
    fn new(capacity: usize, size: usize) -> PyResult<Self> {
        if !(2..=256).contains(&capacity)
            || !(1..=64 * 1024 * 1024).contains(&size)
            || size * capacity > 512 * 1024 * 1024
        {
            return Err(PyValueError::new_err("Invalid camera pool size"));
        }
        Ok(Self {
            slots: (0..capacity).map(|_| Arc::new(vec![0; size])).collect(),
            order: (0..capacity).collect(),
            latest: None,
            writing: None,
        })
    }

    fn reserve(&mut self) -> Option<usize> {
        if self.writing.is_some() {
            return None;
        }
        let index = self.order.iter().position(|&slot| {
            Some(slot) != self.latest && Arc::strong_count(&self.slots[slot]) == 1
        })?;
        self.writing = Some(self.order.remove(index));
        self.writing
    }

    fn write(&mut self, slot: usize, pixels: &[u8]) -> PyResult<()> {
        if self.writing != Some(slot) || self.slots[slot].len() != pixels.len() {
            return Err(PyValueError::new_err("Invalid write"));
        }
        let dst = Arc::get_mut(&mut self.slots[slot])
            .ok_or_else(|| PyBufferError::new_err("Slot in use"))?;
        dst.copy_from_slice(pixels);
        Ok(())
    }

    fn finish(&mut self, slot: usize, accepted: bool) -> PyResult<()> {
        if self.writing != Some(slot) {
            return Err(PyValueError::new_err("Invalid reservation"));
        }
        if accepted {
            self.order.push(slot);
            self.latest = Some(slot);
        } else {
            self.order.insert(0, slot);
        }
        self.writing = None;
        Ok(())
    }

    fn owned<'py>(&self, py: Python<'py>, slot: usize) -> PyResult<Bound<'py, PyBytes>> {
        let pixels = self
            .slots
            .get(slot)
            .ok_or_else(|| PyBufferError::new_err("Invalid slot"))?;
        if Arc::strong_count(pixels) == 1 {
            return Err(PyBufferError::new_err("Slot not pinned"));
        }
        Ok(PyBytes::new(py, pixels))
    }

    fn pin<'py>(&self, py: Python<'py>, slot: usize) -> PyResult<Bound<'py, PyMemoryView>> {
        if !self.order.contains(&slot) {
            return Err(PyBufferError::new_err("Slot unavailable"));
        }
        let pin = Bound::new(
            py,
            Pin {
                pixels: self.slots[slot].clone(),
            },
        )?;
        PyMemoryView::from(pin.as_any())
    }
}

#[pymodule]
fn cosi_camera(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Pool>()
}
