#!/bin/sh
# Add photo texturing to a kit that already builds 3D models (kit/install_mesh.sh). Run on the Mac, kit reachable
# and online:   ./kit/install_texture.sh
# Downloads about 1.3 GB onto the kit: NVIDIA's graphics libraries (29 system packages, new ones only: nothing
# already on the kit is upgraded or removed) and NVIDIA's build of torch for this processor, which goes into the
# model builder's own Python environment at /opt/determ-mesh-env. The packages added are listed in
# /opt/determ-mesh-env/apt-added.txt.
# Undo:   kit_ssh.sh sudo 'xargs apt-get purge -y < /opt/determ-mesh-env/apt-added.txt; /opt/determ-mesh-env/bin/pip uninstall -y torch'
# Without this, models are still built, with one colour per triangle corner and no photo texture.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"; SSH="$HERE/tools/kit_ssh.sh"
ENV=/opt/determ-mesh-env
TORCH=https://developer.download.nvidia.com/compute/redist/jp/v512/pytorch/torch-2.1.0a0+41361538.nv23.06-cp38-cp38-linux_aarch64.whl
"$SSH" sudo "set -e; [ -x $ENV/bin/python ] || { echo run kit/install_mesh.sh first; exit 1; }; export DEBIAN_FRONTEND=noninteractive; before=\$(mktemp); dpkg-query -W -f \"\\\${Package}\\n\" | sort > \$before; apt-get install -y --no-install-recommends cuda-libraries-11-4 libcudnn8 libopenblas-base cuda-nvtx-11-4 cuda-cupti-11-4 > /dev/null; dpkg-query -W -f \"\\\${Package}\\n\" | sort | comm -13 \$before - >> $ENV/apt-added.txt; sort -u -o $ENV/apt-added.txt $ENV/apt-added.txt; ldconfig; $ENV/bin/pip install -q --no-cache-dir $TORCH; $ENV/bin/pip install -q --no-cache-dir numpy==1.24.4; $ENV/bin/python -c \"import torch, open3d, numpy; assert torch.cuda.is_available(), 'torch cannot see the graphics chip'; print('torch', torch.__version__, 'on', torch.cuda.get_device_name(0))\"; systemctl restart determ-agent"
echo "Models built on the kit now get a photo texture."
