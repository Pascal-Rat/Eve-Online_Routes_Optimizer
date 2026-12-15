# Third-party notices

This project uses data from EVE Online's public EVE Swagger Interface (ESI) and contains a subset
of the EVE Online Static Data Export (SDE) for systems, stations and routing. Use of CCP tools and
game data is subject to the
[CCP Developer License Agreement](https://developers.eveonline.com/license-agreement).

Required CCP proprietary notice:

> © 2014 CCP hf. All rights reserved. “EVE”, “EVE Online”, “CCP”, and all related logos and images
> are trademarks or registered trademarks of CCP hf.

This project is an independent third-party tool and does not represent itself as CCP or an agent of
CCP.

Optional gate-threat snapshots use public killmail data returned by the
[zKillboard API](https://zkillboard.com/api/docs/). zKillboard is a
third-party service, is not bundled with this project, and remains subject to its own terms and data
availability. The project name and threat classifications do not imply endorsement by zKillboard.

Compiled wheels include shared libraries from the [Google OR-Tools C++ SDK
9.15.6755](https://github.com/google/or-tools/releases/tag/v9.15). OR-Tools is copyright
Google LLC and distributed under Apache 2.0. The SDK's supplied licenses, including
SCIP and SoPlex notices, are installed in `eve_courier_optimizer/licenses/`.
See the [upstream dependencies](https://github.com/google/or-tools/tree/v9.15/cmake)
for the corresponding third-party projects.

Project-owned source code and documentation are licensed separately under the [MIT License](LICENSE).
MIT does not grant rights in CCP, zKillboard, Google, or other third-party intellectual property or
data. Those materials remain governed by their respective owners' terms and notices above.

## pybind11

The native modules use [pybind11](https://github.com/pybind/pybind11).
The following notice applies to the binding code included in compiled distributions.

```text
Copyright (c) 2016 Wenzel Jakob <wenzel.jakob@epfl.ch>, All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its contributors
   may be used to endorse or promote products derived from this software
   without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

Please also refer to the file .github/CONTRIBUTING.md, which clarifies licensing of
external contributions to this project including patches, pull requests, etc.
```
