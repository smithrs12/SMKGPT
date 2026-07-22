# AI Trading Bot - Deployment Guide

## 🚀 Quick Deploy to Render

### Prerequisites
- Render account (free tier available)
- Alpaca Trading account (paper trading recommended)
- Redis database (optional, but recommended)

### Step 1: Fork/Clone Repository
```bash
git clone <your-repo-url>
cd <your-repo-directory>
```

### Step 2: Set Up Render Service

1. **Create New Web Service**
   - Go to [Render Dashboard](https://dashboard.render.com/)
   - Click "New +" → "Web Service"
   - Connect your GitHub repository

2. **Configure Service Settings**
   - **Name**: `daytrading-app` (or your preferred name)
   - **Environment**: `Docker`
   - **Region**: Choose closest to you
   - **Branch**: `main` (or your default branch)
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `streamlit run app.py --server.port $PORT --server.address 0.0.0.0 --server.headless true --server.enableCORS false --server.enableXsrfProtection false`

### Step 3: Environment Variables

Add these environment variables in Render:

#### Required Variables
```
REDIS_URL=your_redis_url_here
ALPACA_PAPER_API_KEY=your_alpaca_paper_api_key
ALPACA_PAPER_SECRET_KEY=your_alpaca_paper_secret_key
```

#### Optional Variables
```
ALPACA_LIVE_API_KEY=your_alpaca_live_api_key
ALPACA_LIVE_SECRET_KEY=your_alpaca_live_secret_key
TRADING_MODE=paper
DEBUG=false
```

### Step 4: Deploy

1. Click "Create Web Service"
2. Wait for build to complete (5-10 minutes)
3. Your app will be available at `https://your-app-name.onrender.com`

## 🔧 Local Development Setup

### Prerequisites
- Python 3.10+
- pip
- Redis (optional)

### Installation

1. **Clone Repository**
```bash
git clone <your-repo-url>
cd <your-repo-directory>
```

2. **Create Virtual Environment**
```bash
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
```

3. **Install Dependencies**
```bash
pip install -r requirements.txt
```

4. **Set Environment Variables**
```bash
export REDIS_URL="redis://localhost:6379"
export ALPACA_PAPER_API_KEY="your_api_key"
export ALPACA_PAPER_SECRET_KEY="your_secret_key"
```

5. **Run the App**
```bash
streamlit run app.py
```

## 🐳 Docker Deployment

### Build and Run Locally
```bash
docker build -t daytrading-app .
docker run -p 8501:8501 -e REDIS_URL=your_redis_url daytrading-app
```

### Deploy to Other Platforms

#### Heroku
1. Create `Procfile`:
```
web: streamlit run app.py --server.port=$PORT --server.address=0.0.0.0
```

2. Deploy:
```bash
heroku create your-app-name
git push heroku main
```

#### Railway
1. Connect your GitHub repository
2. Set environment variables
3. Deploy automatically

## 🔍 Troubleshooting

### Common Issues

#### 1. Build Failures
- **Issue**: Python version mismatch
- **Solution**: Ensure Python 3.10.12 is used (already configured)

#### 2. Import Errors
- **Issue**: Missing dependencies
- **Solution**: Check `requirements.txt` is up to date

#### 3. Redis Connection Issues
- **Issue**: SSL configuration problems
- **Solution**: Use `rediss://` for SSL, `redis://` for non-SSL

#### 4. Streamlit Configuration
- **Issue**: Headless mode not working
- **Solution**: Ensure all Streamlit environment variables are set

#### 5. Alpaca API Issues
- **Issue**: API key not working
- **Solution**: Verify keys are correct and account is active

### Testing Your Deployment

1. **Run Startup Test**
```bash
python3 test_startup.py
```

2. **Check Logs**
- View Render logs in dashboard
- Check for specific error messages

3. **Verify Environment Variables**
- Ensure all required variables are set
- Check for typos in variable names

## 📊 Monitoring

### Health Checks
- App should respond at root URL
- Redis connection should be established
- Alpaca API should be accessible

### Performance
- Monitor memory usage
- Check CPU utilization
- Watch for timeout errors

## 🔒 Security

### Best Practices
1. Never commit API keys to repository
2. Use environment variables for secrets
3. Enable HTTPS in production
4. Regular security updates

### API Key Management
- Use paper trading keys for testing
- Rotate keys regularly
- Monitor API usage

## 📈 Scaling

### Render Free Tier Limits
- 750 hours/month
- 512MB RAM
- Shared CPU

### Upgrading
- Consider paid plans for production
- Add Redis for better performance
- Monitor resource usage

## 🆘 Support

### Getting Help
1. Check this guide first
2. Review error logs
3. Test locally before deploying
4. Check Render documentation

### Useful Links
- [Render Documentation](https://render.com/docs)
- [Streamlit Documentation](https://docs.streamlit.io/)
- [Alpaca API Documentation](https://alpaca.markets/docs/)

---

**Note**: This app is for educational purposes. Always test with paper trading before using real money.
