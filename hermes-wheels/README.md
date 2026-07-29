# hermes-wheels — 폐쇄망 오프라인 설치용 휠 번들

hermes-agent 0.19.0 **+ 전체 의존성**을 리눅스(manylinux x86_64) / Python 3.12 휠로
미리 받아둔 것. 폐쇄망 Docker 빌드에서 사내 PyPI 미러가 openai/setuptools 등 연결을
끊는(ConnectionResetError) 문제를 우회하려고, **미러 없이 오프라인 설치**한다.

## Dockerfile 사용법 (베이스: python:3.12)
    # COPY . /project/  로 이 폴더가 이미지에 들어옴 (/project/hermes-wheels)
    RUN sudo pip install --no-index --find-links=/project/hermes-wheels hermes-agent==0.19.0
  - `--no-index`     : 사내 미러/PyPI 안 봄 (연결끊김 원천 차단)
  - `--find-links`   : 이 폴더의 휠들로만 설치
  - 빌드도, setuptools 다운로드도 없음 (전부 사전빌드 휠)

## 갱신 방법 (버전 올릴 때 — 인터넷 되는 곳에서)
    pip download hermes-agent==<버전> \
      --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --platform any \
      --python-version 312 --only-binary=:all: -d hermes-wheels/

## 주의
- 대상: **Python 3.12 / linux x86_64**. 베이스 이미지가 다르면(3.11 등) 다시 받을 것.
- 바이너리(휠)라 용량이 큼(~39MB). 부담되면 git-lfs 로 옮겨도 됨.
