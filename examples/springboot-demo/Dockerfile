# Jar kommt aus dem Maven-Step (target/app.jar), hier nur das Laufzeit-Image.
FROM eclipse-temurin:21-jre-alpine
ARG VERSION=dev
ENV APP_VERSION=${VERSION}
RUN addgroup -S app && adduser -S app -G app
USER app
COPY target/app.jar /app/app.jar
EXPOSE 8080
ENTRYPOINT ["java", "-XX:MaxRAMPercentage=75", "-jar", "/app/app.jar"]
