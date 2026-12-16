# simcore-predict: the Praenora predict step (capability pmp.predict@0.1.0) as a Python module on
# inflect-sim-core. Built against an installed praenora-runtime whose Python environment holds
# inflect-sim-core (the environment the provider sim-core runs in):
#
#   cmake -S praenora_module -B build/praenora_module -DCMAKE_PREFIX_PATH=<praenora-runtime prefix>
#   cmake --build build/praenora_module
#
# Test vectors (TEST_VECTORS) come once the message layout is agreed; see README.md.
cmake_minimum_required(VERSION 3.24)
project(simcore_predict VERSION 0.1.0 LANGUAGES CXX)

find_package(Praenora 0.3 REQUIRED COMPONENTS ModuleSDK)

praenora_add_python_module(simcore_predict
    NAME simcore-predict
    VERSION 0.1.0
    CAPABILITIES pmp.predict@0.1.0
    CLASS simcore_predict.module:Predict
    PYTHON_SOURCES simcore_predict
    MANIFEST_TEMPLATE simcore-predict.pmm.json.in)
