# A script of your own on the image with ABS. Your packages: RUN pip install --user <package>
# The same image from the sources, in the folder of the repository:
# docker build --platform linux/amd64 -f server.Dockerfile -t ghcr.io/maestroofautomation/antidetect-browser-solution:server .
FROM ghcr.io/maestroofautomation/antidetect-browser-solution:server
COPY visit.py ./
CMD ["python", "visit.py"]
