FROM sha256:2cf35248c31e2eeea42e5abb11e332c3c2811fbac6d759d4e45e73904bbe7faf
USER 0
COPY wheels/ /tmp/native-wheels/
RUN python -c "import zipfile,pathlib; [zipfile.ZipFile(p).extractall('/opt/sica-fileedit-site') for p in pathlib.Path('/tmp/native-wheels').glob('*.whl')]"
ENV PYTHONPATH=/opt/sica-fileedit-site:/opt/site-packages
USER 65534:65534
