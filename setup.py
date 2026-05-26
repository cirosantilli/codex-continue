#!/usr/bin/env python3

from setuptools import find_packages, setup


def readme():
    with open("README.md", encoding="utf-8") as f:
        return f.read()


setup(
    name="codex-continue",
    version="0.1.0",
    description="Run Codex in a pty and automatically continue after usage-limit resets",
    long_description=readme(),
    long_description_content_type="text/markdown",
    author="Ciro Santilli",
    author_email="ciro.santilli.contact@gmail.com",
    packages=find_packages(exclude=["tests", "tests.*"]),
    include_package_data=True,
    scripts=["codex-continue"],
    install_requires=["pexpect>=4.8"],
    python_requires=">=3.10",
)
