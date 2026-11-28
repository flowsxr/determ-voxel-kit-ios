#!/bin/sh
# Add 3D model building to a kit that already has the Determ Scan agent. Run on the Mac, kit reachable and online:
#   ./kit/install_mesh.sh          undo with: kit_ssh.sh sudo 'rm -rf /opt/determ-mesh-env'
# Downloads about 150 MB onto the kit: Open3D (built for this processor), numpy and Pillow, into a Python
# environment of their own at /opt/determ-mesh-env. Nothing in the system Python or the vendor's software changes.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"; SSH="$HERE/tools/kit_ssh.sh"
ENV=/opt/determ-mesh-env
"$SSH" sudo "set -e; mkdir -p $ENV && cd $ENV; [ -f virtualenv.pyz ] || curl -fsSL -o virtualenv.pyz https://bootstrap.pypa.io/virtualenv/3.8/virtualenv.pyz; [ -x bin/python ] || python3 virtualenv.pyz . -q; bin/pip install -q --no-deps open3d==0.18.0 numpy==1.24.4; bin/pip install -q pillow plotly dash; bin/python -c \"import open3d, PIL, numpy; print(open3d.__version__, numpy.__version__)\"; systemctl restart determ-agent"
echo "3D models can now be built on the kit."
