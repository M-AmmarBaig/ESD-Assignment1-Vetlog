"""
Automates generation of Python gRPC stubs from protos/vetlog_ingest.proto.
Includes package import patching for robust multi-environment usage.
"""

import os
import sys
import subprocess

def generate_protos():
    root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    proto_dir = os.path.join(root_dir, "protos")
    output_dir = os.path.join(root_dir, "app", "grpc_gen")
    proto_file = os.path.join(proto_dir, "vetlog_ingest.proto")

    os.makedirs(output_dir, exist_ok=True)
    with open(os.path.join(output_dir, "__init__.py"), "w", encoding="utf-8") as f:
        pass

    cmd = [
        sys.executable,
        "-m",
        "grpc_tools.protoc",
        f"-I{proto_dir}",
        f"--python_out={output_dir}",
        f"--grpc_python_out={output_dir}",
        proto_file,
    ]

    print(f"Executing: {' '.join(cmd)}")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Error generating stubs:\n{result.stderr}")
        sys.exit(result.returncode)

    # Patch the relative import issue in vetlog_ingest_pb2_grpc.py
    grpc_py_path = os.path.join(output_dir, "vetlog_ingest_pb2_grpc.py")
    if os.path.exists(grpc_py_path):
        with open(grpc_py_path, "r", encoding="utf-8") as f:
            content = f.read()
        
        target = "import vetlog_ingest_pb2 as vetlog__ingest__pb2"
        replacement = "try:\n    from . import vetlog_ingest_pb2 as vetlog__ingest__pb2\nexcept ImportError:\n    import vetlog_ingest_pb2 as vetlog__ingest__pb2"
        
        if target in content:
            content = content.replace(target, replacement)
            with open(grpc_py_path, "w", encoding="utf-8") as f:
                f.write(content)
            print("Successfully patched package imports in vetlog_ingest_pb2_grpc.py")

    print(f"gRPC stubs successfully generated in {output_dir}")

if __name__ == "__main__":
    generate_protos()
